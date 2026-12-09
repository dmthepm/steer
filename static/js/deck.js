function _hasActiveActionToast() {
  const el = document.getElementById("toast");
  return Boolean(el && el.classList && el.classList.contains("show") && el.classList.contains("has-undo"));
}

function reconcileActiveOwner() {
  if (activeOwner === "all") return false;
  const owners = [...new Set(allItems.map(i => i.owner))];
  if (!owners.includes(activeOwner)) {
    const cleared = activeOwner;
    activeOwner = "all";
    if (allItems.length > 0 && typeof toast === "function" && !_hasActiveActionToast()) {
      toast(`${ownerName(cleared)} clear · Back to All`);
    }
    return true;
  }
  if (owners.length <= 1) {
    activeOwner = "all";
    return true;
  }
  return false;
}

function renderFilters() {
  reconcileActiveOwner();
  const owners = [...new Set(allItems.map(i => i.owner))];
  const el = document.getElementById("filters");
  if (!allItems.length) { el.innerHTML = ""; return; }
  // Count-gated: All · N › System · N › hairline › businesses that hold cards.
  const keys = owners.length > 1 ? ["all", ...systemFirst(owners)] : ["all"];
  const arrow = sortDir === "newest" ? "↓" : "↑";
  const chips = keys.map(o => {
    const count = o === "all" ? allItems.length : allItems.filter(i => i.owner === o).length;
    const isActive = activeOwner === o;
    const base = o === "all" ? `All · ${count}` : `${ownerName(o)} · ${count}`;
    const label = isActive ? `${base} ${arrow}` : base;
    const sys = o !== "all" && isSystemOwnerPwa(o);
    const chip = `<button class="chip${sys ? " is-system" : ""}${isActive ? " active" : ""}" data-owner="${esc(o)}">${sys ? ownerMarkHtml(o, label) : esc(label)}</button>`;
    return sys && keys.length > 2 ? chip + WS_DIVIDER_HTML : chip;
  });
  el.innerHTML = chips.join("");
  el.querySelectorAll(".chip").forEach(btn => {
    btn.onclick = () => {
      if (activeOwner === btn.dataset.owner) {
        sortDir = sortDir === "newest" ? "oldest" : "newest";
        toast(sortDir === "newest" ? "Newest first ↓" : "Oldest first ↑");
      } else {
        activeOwner = btn.dataset.owner;
      }
      renderFilters();
      renderDeck();
    };
  });
}

function sortOptions(rawOpts) {
  return [...(Array.isArray(rawOpts) ? rawOpts : [])].sort((a, b) => {
    const ka = String(a.key || ""), kb = String(b.key || "");
    const na = Number(ka), nb = Number(kb);
    if (!Number.isNaN(na) && !Number.isNaN(nb)) return na - nb;
    return ka.localeCompare(kb, undefined, {numeric: true, sensitivity: "base"});
  });
}

function parseOptionDisplay(o) {
  const raw = String((o && o.label) || "").trim();
  const isRec = Boolean(o && o.recommended) || /\brec\b|\brecommended\b/i.test(raw);
  let cleanLabel = raw
    .replace(/^(?:recommended|rec)\s*[:\-—–]\s*/i, "")
    .replace(/\s*\((?:recommended|rec)\)\s*$/i, "")
    .trim() || raw;
  const detail = String((o && o.detail) || "").trim();
  return { isRec, cleanLabel, detail };
}

function chooseOption(ev, code, idx) {
  captureTap(ev);
  const item = allItems.find(i => i.code === code);
  if (!item) return;
  const opts = sortOptions(item.options);
  const opt = opts[idx];
  if (!opt) return;
  decide(code, "option", `${opt.key}: ${opt.label}`, [], [], { intent: "decision" });
}

/* Intent shapes and provider marks come from SteerCore as fixed markup picked by an allowlisted key. */
function _deckCore() {
  return typeof window !== "undefined" && window.SteerCore ? window.SteerCore : null;
}

function intentIconHtml(intent) {
  const c = _deckCore();
  return c && typeof c.intentIconSvg === "function" ? c.intentIconSvg(intent) : "";
}

/** One quiet 12px mono provider mark for a turn or Working row; "" when the provider is unknown. */
function providerMarkHtml(row) {
  const c = _deckCore();
  const m = c && typeof c.providerMark === "function" ? c.providerMark(row) : null;
  if (!m) return "";
  return `<span class="prov-mark-wrap" title="${esc(m.label)}">${c.providerMarkSvg(m.key)}</span>`;
}

// The Show visual note names the operator's active theme so the agent's visual matches the PWA.
function quickSteerThemeOpts() {
  const theme = typeof activeThemeKey === "function" ? activeThemeKey() : "dither";
  const scheme = typeof resolvedThemeScheme === "function" ? resolvedThemeScheme(theme) : "dark";
  return { theme, scheme };
}

function _qsItem(code) {
  return (activeDetailItem && activeDetailItem.code === code ? activeDetailItem : null)
    || allItems.find(i => i.code === code)
    || (Array.isArray(parkedActionItems) ? parkedActionItems.find(i => i.code === code) : null)
    || snoozedItems.find(i => i.code === code) || null;
}

/** The chip `id` for a card, rebuilt from SteerCore at tap time (the stage and theme are read fresh). */
function quickSteerChip(item, id) {
  const c = _deckCore();
  if (!item || !c || typeof c.quickSteerChips !== "function") return null;
  return c.quickSteerChips(item, quickSteerThemeOpts()).find(x => x.id === id) || null;
}

// One Quick-Steer strip for deck and Detail: SteerCore.quickSteerChips(item) decides the chips (slot 3 is
// 2nd opinion, then Stress-test, then nothing); each word leads with its 12px mono intent shape.
function renderQuickSteerRow(item, inDetail) {
  const c = _deckCore();
  const chips = c && typeof c.quickSteerChips === "function" ? c.quickSteerChips(item) : [];
  if (!chips.length) return `<div class="qsteer-row" data-qsteer-pending="${esc(item.code)}"></div>`;
  return `<div class="qsteer-row">${chips.map(ch => `<button class="qsteer-chip" type="button" data-qsteer="${esc(ch.id)}"
      data-qsteer-code="${esc(item.code)}"${inDetail ? " data-qsteer-detail" : ""}>${intentIconHtml(ch.intent)}${esc(ch.label)}</button>`).join("")}
  </div>`;
}

function runQuickSteer(ev, code, id, inDetail) {
  const item = _qsItem(code);
  const chip = quickSteerChip(item, id);
  if (!chip) return;
  if (!chip.send) {
    prefillSteer(code, inDetail, chip.note);
    return;
  }
  captureTap(ev);
  const extra = chip.review ? { intent: chip.intent, target_provider: chip.provider } : { intent: chip.intent };
  decide(code, "steer", chip.note, [], [], extra);
}

if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
  document.addEventListener("click", ev => {
    const t = ev.target && typeof ev.target.closest === "function" ? ev.target.closest("[data-qsteer]") : null;
    if (!t) return;
    ev.stopPropagation();
    runQuickSteer(ev, t.dataset.qsteerCode, t.dataset.qsteer, t.hasAttribute("data-qsteer-detail"));
  });
  // SteerCore is a module that lands after the classic scripts: fill any strip painted before it.
  window.addEventListener("steercore", () => {
    for (const el of document.querySelectorAll("[data-qsteer-pending]")) {
      const it = _qsItem(el.dataset.qsteerPending);
      if (it) el.outerHTML = renderQuickSteerRow(it, Boolean(el.closest("#detailPage")));
    }
  });
}

function prefillSteer(code, inDetail, prefix) {
  const ta = document.getElementById(inDetail ? "detail-steer-in" : ("steer-in-" + code));
  if (!ta) return;
  if (!ta.value.startsWith(prefix)) ta.value = prefix + ta.value;
  ta.focus();
  ta.selectionStart = ta.selectionEnd = ta.value.length;
}

function renderActionControls(item, inDetail) {
  const opts = sortOptions(item.options);
  const steerFn = inDetail ? "toggleDetailSteer()" : `toggleSteer('${esc(item.code)}')`;
  const isStale = (Date.now() - Date.parse(item.created_at)) / 3600000 >= 48;
  const staleRefreshBtn = (!inDetail && isStale)
    ? `<button class="btn-refresh-stale" type="button" data-qsteer="fresh" data-qsteer-code="${esc(item.code)}">${intentIconHtml("freshness")}Refresh</button>`
    : '';
  if (opts.length) {
    const rows = opts.map((o, idx) => {
      const d = parseOptionDisplay(o);
      return `<button class="opt-btn ${d.isRec ? 'is-rec' : ''}" type="button" onclick="chooseOption(event, '${esc(item.code)}', ${idx})">
        <span class="opt-key">${esc(o.key)}</span>
        <span class="opt-lbl">${esc(d.cleanLabel)}${d.isRec ? '<span class="opt-rec-tag">Rec</span>' : ''}${d.detail ? `<span class="opt-detail-sub">${esc(d.detail)}</span>` : ''}</span>
      </button>`;
    }).join("");
    return `<div class="option-stack">${rows}</div>
      <div class="secondary-bar">
        <button class="btn-steer-full" type="button" onclick="${steerFn}">Steer…</button>
        ${staleRefreshBtn}
        ${inDetail ? '' : `<button class="btn-snooze" type="button" aria-label="Snooze" onclick="openSnooze('${esc(item.code)}')">${CLOCK_ICON} Snooze</button>`}
      </div>`;
  }
  if (item.kind === "action") {
    const code = esc(item.code);
    const isParked = Boolean(
      item.parked || (typeof parkedActionItems !== "undefined" && Array.isArray(parkedActionItems) && parkedActionItems.some(i => i.code === item.code))
    );
    const parkLabel = isParked ? "Move to deck" : "Save for later";
    const nextParked = isParked ? "false" : "true";
    return `<div class="action-card-controls">
      <button class="btn btn-action-done" type="button" onclick="captureTap(event);decide('${code}','done')">✓ Done</button>
      <button class="btn btn-action-park" type="button" onclick="event.stopPropagation();parkActionCard('${code}',${nextParked})">${parkLabel}</button>
      <button class="btn btn-reply" type="button" onclick="${steerFn}">Reply</button>
    </div>`;
  }
  if (item.kind === "notice") {
    return `<div class="notice-action-row">
      <button class="btn btn-approve btn-notice-ack" type="button" onclick="captureTap(event);decide('${esc(item.code)}','ack')">✓ Got it</button>
      <button class="btn btn-reply" type="button" onclick="${steerFn}">Reply</button>
    </div>`;
  }
  return `<div class="actions">
    <button class="btn btn-approve" type="button" onclick="captureTap(event);decide('${esc(item.code)}','yes')">
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>
      Yes
    </button>
    <button class="btn btn-no" type="button" onclick="captureTap(event);decide('${esc(item.code)}','no')">No</button>
    <button class="btn btn-steer" type="button" onclick="${steerFn}">Steer</button>
    ${inDetail ? '' : `<button class="btn-snooze" type="button" aria-label="Snooze" onclick="openSnooze('${esc(item.code)}')">${CLOCK_ICON}</button>`}
  </div>`;
}

/* ---- Inline Brand-Icon Text Enrichment (Linear issues, GitHub PRs, Sentry, etc.) ---- */
function formatInline(raw, item = null) {
  const links = (item && item.links) || [];
  const enrich = (item && item.owner && WORKSPACE_ENRICHMENT[item.owner]) || null;
  const issueBaseByPrefix = {};
  for (const cfg of Object.values(WORKSPACE_ENRICHMENT || {})) {
    if (cfg && cfg.issue_prefix && cfg.linear_base_url) {
      issueBaseByPrefix[String(cfg.issue_prefix).toUpperCase()] = String(cfg.linear_base_url).replace(/\/+$/, "");
    }
  }
  const placeholders = [];
  const stash = (htmlStr) => {
    const idx = placeholders.length;
    placeholders.push(htmlStr);
    return `\u0000REF${idx}\u0000`;
  };

  // 1. Markdown links [label](url)
  let s = String(raw || "");
  s = s.replace(/\[([^\]]{1,80})\]\((https?:\/\/[^\s)]+)\)/g, (_, lbl, url) => {
    const b = linkBrand(url);
    return stash(`<a class="inline-ref ${b.cls}" href="${esc(url)}" target="_blank" rel="noopener noreferrer" onclick="event.stopPropagation()">${b.icon}<span>${esc(lbl)}</span></a>`);
  });

  // 2. Bare URLs
  s = s.replace(/https?:\/\/[^\s<>)\]]+/g, (url) => {
    const cleanUrl = url.replace(/[.,;:!?]+$/, "");
    const trail = url.slice(cleanUrl.length);
    const b = linkBrand(cleanUrl);
    let shortLbl = cleanUrl;
    try {
      const u = new URL(cleanUrl);
      if (b.host === "Linear") {
        const m = u.pathname.match(/\/issue\/([A-Z]+-\d+)/i);
        shortLbl = m ? m[1].toUpperCase() : "Linear";
      } else if (b.host === "GitHub") {
        const m = u.pathname.match(/\/pull\/(\d+)/i);
        shortLbl = m ? `PR #${m[1]}` : u.pathname.replace(/^\//, "").slice(0, 28);
      } else {
        shortLbl = u.hostname.replace(/^www\./, "");
      }
    } catch (_) {}
    return stash(`<a class="inline-ref ${b.cls}" href="${esc(cleanUrl)}" target="_blank" rel="noopener noreferrer" onclick="event.stopPropagation()">${b.icon}<span>${esc(shortLbl)}</span></a>`) + trail;
  });

  // 3. Linear issue tokens (e.g. ENG-214) -> Linear icon chip via explicit item.links OR configured workspace enrichment
  s = s.replace(/`?\b([A-Z]{2,8}-\d{2,5})\b`?/g, (full, token) => {
    const matchLk = links.find(lk => (lk.url || "").toLowerCase().includes(`/issue/${token.toLowerCase()}`));
    const prefix = token.split("-", 1)[0].toUpperCase();
    const base = issueBaseByPrefix[prefix];
    if (!matchLk && !base) return full;
    const url = matchLk ? matchLk.url : `${base}/${token}`;
    return stash(`<a class="inline-ref is-linear" href="${esc(url)}" target="_blank" rel="noopener noreferrer" onclick="event.stopPropagation()">${LINEAR_ICON}<span>${esc(token)}</span></a>`);
  });

  // 4. Inline PR #1840 / repo#1840 / #1840 tokens -> GitHub icon chip
  const ghOrgUrl = enrich && enrich.github_org_url ? String(enrich.github_org_url).replace(/\/+$/, "") : "";
  const ghRepo = enrich && enrich.default_repo ? String(enrich.default_repo).trim() : "";
  const ghFallbackBase = (ghOrgUrl && ghRepo) ? `${ghOrgUrl}/${ghRepo}/pull` : "";
  const repoRePart = ghRepo ? `(?:[a-z0-9_.-]+\\/)?${_escapeRegexChars(ghRepo)}#(\\d{3,5})|` : "()";
  const prRe = new RegExp("`?(?:" + repoRePart + "\\b(?:App\\s+)?PR\\s*#?(\\d{3,5})\\b|#(\\d{4,5})\\b)`?", "gi");
  s = s.replace(prRe, (full, p0, p1, p2) => {
    const num = p0 || p1 || p2;
    if (!num) return full;
    const matchLk = links.find(lk => new RegExp(`/pull/${num}(?:$|[^0-9])`).test(lk.url || ""));
    if (!matchLk && !ghFallbackBase) return full;
    const url = matchLk ? matchLk.url : `${ghFallbackBase}/${num}`;
    const label = p1 ? `PR #${num}` : `#${num}`;
    return stash(`<a class="inline-ref is-gh" href="${esc(url)}" target="_blank" rel="noopener noreferrer" onclick="event.stopPropagation()">${GH_ICON}<span>${esc(label)}</span></a>`);
  });

  s = esc(s);
  s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
  s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>");
  s = s.replace(/\u0000REF(\d+)\u0000/g, (_, idx) => placeholders[Number(idx)] || "");
  return s;
}

/* ---- HS111: Dedicated Living Alert Card & Detail Rendering (100% XSS-safe) ---- */
function isAlertItem(item) {
  return !!(item && item.alert_meta && typeof item.alert_meta === "object" && !Array.isArray(item.alert_meta));
}

/* Sentry closeout is one optional adapter: provider-agnostic `steer alert` cards (source "monitor") never show it. */
function isSentryAlert(meta) {
  const src = String((meta && meta.source) || "sentry").toLowerCase();
  return src === "sentry" || src === "incident-watch";
}

function formatAlertPtTime(isoStr, includeDate = false) {
  if (!isoStr || typeof isoStr !== "string") return "";
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return "";
  try {
    const opts = includeDate
      ? { timeZone: "America/Los_Angeles", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }
      : { timeZone: "America/Los_Angeles", hour: "numeric", minute: "2-digit" };
    return d.toLocaleString("en-US", opts) + " PT";
  } catch (_) {
    const opts = includeDate
      ? { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }
      : { hour: "numeric", minute: "2-digit" };
    return d.toLocaleString("en-US", opts);
  }
}

function alertSeverityInfo(meta) {
  const raw = String((meta && meta.severity) || "watch").toLowerCase();
  if (raw === "urgent") return { key: "urgent", label: "Urgent" };
  if (raw === "resolved") return { key: "resolved", label: "Resolved" };
  return { key: "watch", label: "Watch" };
}

function alertOwnerStatus(meta, item) {
  const who = String((meta && meta.owner_label) || (meta && meta.owner_role) || ownerName(item.owner));
  const sev = alertSeverityInfo(meta).key;
  const hasBreakdown = !!(meta && meta.breakdown && typeof meta.breakdown === "object" && String(meta.breakdown.body || "").trim());
  const ws = String((meta && meta.wake_status) || "").toLowerCase();
  if (sev === "resolved" || ws === "resolved") return { who, state: "Resolved", cls: "is-resolved" };
  if (hasBreakdown || ws === "breakdown_posted") return { who, state: "Breakdown posted", cls: "is-posted" };
  if (ws === "quota_exhausted") return { who, state: "Quota at 100%", cls: "is-urgent" };
  if (ws === "breaker") return { who, state: "Auto-wake paused", cls: "" };
  if (ws === "woken" || ws === "delivered" || ws === "uncertain" || ws === "investigating") {
    return { who, state: "Investigating", cls: "" };
  }
  return { who, state: "Monitoring", cls: "" };
}

function alertMetricsParts(meta, includeFirstSeen = false) {
  const parts = [];
  if (meta && typeof meta.events === "number" && Number.isFinite(meta.events)) {
    parts.push(`${meta.events} ${meta.events === 1 ? "event" : "events"}`);
  }
  if (meta && typeof meta.users === "number" && Number.isFinite(meta.users)) {
    parts.push(`${meta.users} ${meta.users === 1 ? "user" : "users"}`);
  }
  if (meta && typeof meta.issue_count === "number" && meta.issue_count > 1) {
    parts.push(`${meta.issue_count} issues`);
  }
  if (includeFirstSeen && meta && meta.first_seen) {
    const fs = formatAlertPtTime(meta.first_seen, true);
    if (fs) parts.push(`First seen ${fs}`);
  }
  if (meta && meta.last_seen) {
    const ls = formatAlertPtTime(meta.last_seen, false);
    if (ls) parts.push(`Last seen ${ls}`);
  }
  return parts;
}

function alertSentryChipHtml(item, meta, stopProp = true) {
  const links = Array.isArray(item.links) ? item.links : [];
  const sentryLk = links.find(lk => lk && safeHttpUrl(lk.url) && /sentry\.io/i.test(String(lk.url)));
  if (!sentryLk) return "";
  const href = safeHttpUrl(sentryLk.url);
  if (!href) return "";
  const lbl = String((meta && meta.short_id) || sentryLk.label || "Sentry");
  const onclk = stopProp ? ' onclick="event.stopPropagation()"' : "";
  return `<a class="alert-sentry-chip" href="${esc(href)}" title="Open ${esc(lbl)} in Sentry" target="_blank" rel="noopener noreferrer"${onclk}>${SENTRY_ICON}<span>${esc(lbl)}</span></a>`;
}

function renderAlertBreakdownHtml(item, meta, inDetail) {
  const bd = (meta && meta.breakdown && typeof meta.breakdown === "object") ? meta.breakdown : null;
  const bdBody = bd ? String(bd.body || "").trim() : "";
  if (bdBody) {
    const byWho = String(bd.sender_label || meta.owner_label || ownerName(item.owner));
    const byWhen = bd.updated_at ? formatAlertPtTime(bd.updated_at, false) : "";
    const byLine = inDetail ? (byWhen ? `${byWho} · ${byWhen}` : byWho) : (byWhen || byWho);
    const bodyInner = inDetail
      ? renderBodyHtml(bdBody, item)
      : `<p class="alert-breakdown-body">${formatInline(bdBody, item)}</p>`;
    const bdCtx = inDetail && bd.context ? String(bd.context).trim() : "";
    const ctxInner = bdCtx ? `<div class="alert-breakdown-ctx">${renderContextHtml(bdCtx, item)}</div>` : "";
    const bdLinks = Array.isArray(bd.links) ? bd.links.filter(lk => lk && safeHttpUrl(lk.url)) : [];
    const linksInner = bdLinks.length ? `<div class="alert-breakdown-links">${bdLinks.map(lk => {
      const href = safeHttpUrl(lk.url);
      const lbl = formatLinkLabel(lk, false);
      return `<a class="link-chip" href="${esc(href)}" title="${esc(lbl)}" target="_blank" rel="noopener noreferrer" onclick="event.stopPropagation()">${linkIcon(lk)}<span class="link-lbl">${esc(lbl)}</span></a>`;
    }).join("")}</div>` : "";
    return `
      <div class="alert-breakdown">
        <div class="alert-breakdown-head">
          <span>Plain-English breakdown</span>
          <span class="alert-breakdown-by">${esc(byLine)}</span>
        </div>
        ${bodyInner}
        ${ctxInner}
        ${linksInner}
      </div>`;
  }
  const ownerSt = alertOwnerStatus(meta, item);
  const wokePt = meta && meta.woke_at ? formatAlertPtTime(meta.woke_at, false) : "";
  const sev = alertSeverityInfo(meta).key;
  let pendingMsg = "";
  if (sev === "resolved") {
    pendingMsg = String(item.body || "").trim() || `${ownerSt.who} alert resolved.`;
  } else if (wokePt && ownerSt.state === "Investigating") {
    pendingMsg = `${ownerSt.who} was woken at ${wokePt} — breakdown incoming.`;
  } else {
    pendingMsg = String(item.body || "").trim() || `${ownerSt.who} is monitoring this alert.`;
  }
  return `
    <div class="alert-breakdown is-pending">
      <div class="alert-breakdown-head">
        <span>Plain-English breakdown</span>
        <span class="alert-breakdown-by">${esc(sev === "resolved" ? "Resolved" : "Awaiting triage")}</span>
      </div>
      <p class="alert-breakdown-body">${esc(pendingMsg)}</p>
    </div>`;
}

function renderAlertTimelineHtml(meta) {
  const hist = (meta && Array.isArray(meta.history)) ? meta.history : [];
  if (!hist.length) return "";
  const rows = hist.map(ev => {
    if (!ev || typeof ev !== "object") return "";
    const sev = String(ev.severity || "").toLowerCase();
    const dotCls = sev === "urgent" ? "is-urgent" : (sev === "resolved" ? "is-resolved" : "");
    const when = formatAlertPtTime(ev.at, false) || "";
    const label = String(ev.label || ev.event || "Updated");
    return `<li class="alert-timeline-item">
      <span class="alert-tl-dot ${dotCls}" aria-hidden="true"></span>
      ${when ? `<span class="alert-tl-time">${esc(when)}</span>` : ""}
      <span class="alert-tl-label">${esc(label)}</span>
    </li>`;
  }).filter(Boolean).join("");
  if (!rows) return "";
  return `
    <section class="alert-timeline" aria-label="Alert timeline">
      <div class="alert-timeline-title">Timeline</div>
      <ol class="alert-timeline-list">${rows}</ol>
    </section>`;
}

function renderAlertCard(item, isNew) {
  const meta = item.alert_meta;
  const sev = alertSeverityInfo(meta);
  const ownerSt = alertOwnerStatus(meta, item);
  const metrics = alertMetricsParts(meta, false);
  const metricsHtml = metrics.length ? `<span class="alert-metrics">${esc(metrics.join(" · "))}</span>` : "";
  const sentryChip = alertSentryChipHtml(item, meta, true);
  const tsDisplay = item.updated_at || item.created_at;
  const code = esc(item.code);
  return `
    <article class="card tappable is-alert is-sev-${sev.key} ${isNew ? 'is-new-flash' : ''}" id="card-${code}" onclick="onCardTap(event, '${code}')">
      <div class="alert-meta">
        ${ownerChipHtml(item.owner)}
        <span class="alert-sev-badge is-${sev.key}">${esc(sev.label)}</span>
        <span class="alert-kind-pill">Alert</span>
        <span class="age">${esc(relAge(tsDisplay))}</span>
      </div>
      ${item.subject ? `<h2 class="alert-subject">${esc(item.subject)}</h2>` : ''}
      ${(metricsHtml || sentryChip) ? `<div class="alert-metrics-row">${metricsHtml}${sentryChip}</div>` : ''}
      <div class="alert-owner-row">
        <span class="alert-owner-pill ${ownerSt.cls}"><span class="alert-owner-dot" aria-hidden="true"></span>${esc(ownerSt.who)} · ${esc(ownerSt.state)}</span>
      </div>
      ${renderAlertBreakdownHtml(item, meta, false)}
      <div class="alert-action-row">
        <button class="btn btn-approve btn-notice-ack" type="button" onclick="captureTap(event);decide('${code}','ack')">✓ Got it</button>
        <button class="btn btn-reply" type="button" onclick="toggleSteer('${code}')">Reply</button>
        <button class="btn btn-reply-icon" type="button" aria-label="Snooze" onclick="openSnooze('${code}')">${CLOCK_ICON}</button>
      </div>
      ${sev.key !== "resolved" && isSentryAlert(meta) ? `<div class="alert-closeout-bar"><button class="btn-alert-closeout" type="button" onclick="event.stopPropagation();requestSentryCloseout('${code}', this)">Ask agent to close in Sentry</button></div>` : ""}
      <div class="steer-box" id="steer-box-${code}">
        ${renderQuickSteerRow(item, false)}
        <textarea id="steer-in-${code}" rows="3" placeholder="Dictate or write how you want this handled…"></textarea>
        <div class="steer-attach-bar" id="steer-att-${code}"></div>
        <input id="steer-file-${code}" type="file" accept="image/*,.md,.markdown,.txt,text/markdown,text/plain" multiple style="display:none" onchange="handleSteerFileChange('${code}', this)" />
        <div class="steer-footer">
          <div class="steer-footer-left">
            <button class="steer-attach-btn" id="steer-attach-btn-${code}" type="button" aria-label="Attach image or file" title="Attach image or file" onclick="pickSteerFiles('${code}')">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>
            </button>
            <button class="btn-cancel" type="button" onclick="toggleSteer('${code}')">Cancel</button>
          </div>
          <button class="btn-steer-send" type="button" onclick="captureTap(event);sendSteer('${code}')">Send steer</button>
        </div>
      </div>
    </article>`;
}

function renderRevPillHtml(item) {
  const n = Number(item && item.revision_count) || 1;
  if (n <= 1) return "";
  return `<span class="rev-pill">Updated ${n}×</span>`;
}

function renderDetailRevisionsHtml(item) {
  const n = Number(item && item.revision_count) || 1;
  const revs = Array.isArray(item && item.revisions) ? item.revisions : [];
  if (n <= 1 || !revs.length) return "";
  const rows = [...revs].reverse().map(r => {
    const revNum = Number(r && r.rev) || n;
    const when = r && r.at ? new Date(r.at).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) : "";
    const who = (r && (r.sender_label || r.sender)) ? String(r.sender_label || r.sender) : "";
    const prev = (r && r.prev_subject) ? String(r.prev_subject) : "";
    return `<li class="rev-row">
      <span class="rev-num">Rev ${revNum}</span>
      ${who ? `<span class="rev-who">${esc(who)}</span>` : ""}
      ${when ? `<span>${esc(when)}</span>` : ""}
      ${prev ? `<span class="rev-prev">Previous: ${esc(prev)}</span>` : ""}
    </li>`;
  }).join("");
  return `<section class="detail-revisions" aria-labelledby="revisionsTitle">
    <h2 id="revisionsTitle">Revisions · ${n}×</h2>
    <ol>${rows}</ol>
  </section>`;
}

function updateHeaderStatus() {
  if (typeof updateHeaderDate === "function") updateHeaderDate();
  const statusEl = typeof document !== "undefined" ? document.getElementById("headerStatus") : null;
  const textEl = typeof document !== "undefined" ? document.getElementById("headerStatusText") : null;
  if (!statusEl || !textEl) return;
  const openCount = Array.isArray(allItems) ? allItems.length : 0;
  if (openCount > 0) {
    statusEl.classList.remove("is-clear");
    textEl.textContent = `${openCount} open`;
  } else {
    statusEl.classList.add("is-clear");
    textEl.textContent = "All clear";
  }
}

/* ---- Device-neutral Action Card (2-tier progressive disclosure, numbered Detail steps, zero checkboxes) ---- */
function isActionItem(item) {
  return Boolean(item && item.kind === "action");
}

function actionStepsCountLabel(item) {
  const meta = (item && item.action_meta && typeof item.action_meta === "object") ? item.action_meta : null;
  const count = Number.isInteger(item && item.step_count)
    ? item.step_count
    : ((meta && Array.isArray(meta.steps)) ? meta.steps.filter(s => typeof s === "string" && s.trim()).length : 0);
  if (!count) return "";
  return `${count} ${count === 1 ? "step" : "steps"}`;
}

function buildActionFeedCueText(item) {
  if (typeof window !== "undefined" && window.SteerCore && typeof window.SteerCore.buildActionFeedCue === "function") {
    return window.SteerCore.buildActionFeedCue(item);
  }
  const meta = (item && item.action_meta && typeof item.action_meta === "object") ? item.action_meta : {};
  const steps = Array.isArray(meta.steps) ? meta.steps.filter(s => typeof s === "string" && s.trim()) : [];
  const stepCount = Number.isInteger(item && item.step_count) ? item.step_count : steps.length;
  const rawContext = String((item && item.context) || "").trim();
  const hasCommands = typeof (item && item.has_commands) === "boolean"
    ? item.has_commands
    : Boolean(rawContext && rawContext.includes("```"));
  const hasLinks = Array.isArray(item && item.links) && item.links.some(lk => lk && safeHttpUrl(lk.url));
  const hasMedia = Boolean(item && (item.has_media || Number(item.media_count || 0) > 0));
  const unblocks = typeof meta.unblocks === "string" ? meta.unblocks.trim() : "";
  const bodyClean = String((item && item.body) || "").trim();
  const hasHiddenBody = Boolean(unblocks && bodyClean && bodyClean !== unblocks && bodyClean !== String((item && item.subject) || "").trim());
  const hasDetails = typeof (item && item.has_details) === "boolean"
    ? item.has_details
    : (stepCount > 0 || hasCommands || Boolean(rawContext) || hasLinks || hasMedia || hasHiddenBody);
  if (!hasDetails) return "";
  const parts = [];
  if (stepCount > 0) parts.push(`${stepCount} ${stepCount === 1 ? "step" : "steps"}`);
  if (hasCommands) parts.push("Commands & details");
  else parts.push("Details");
  return parts.join(" · ");
}

function renderActionBodyHtml(item, inDetail = false) {
  const meta = (item && item.action_meta && typeof item.action_meta === "object") ? item.action_meta : {};
  const unblocks = typeof meta.unblocks === "string" ? meta.unblocks.trim() : "";
  const steps = Array.isArray(meta.steps) ? meta.steps.filter(s => typeof s === "string" && s.trim()) : [];

  const unblocksHtml = unblocks
    ? `<div class="action-unblocks${inDetail ? "" : " is-feed"}"><span class="action-unblocks-lbl">Unblocks:</span><span class="action-unblocks-txt">${esc(unblocks)}</span></div>`
    : "";

  const bodyClean = String(item.body || "").trim();
  const isDuplicateBody = !bodyClean
    || bodyClean === unblocks
    || bodyClean === String(item.subject || "").trim()
    || (steps.length > 0 && bodyClean === steps[0]);

  if (!inDetail) {
    // Tier 1 (Feed): strictly compact — Unblocks OR 1-line feed_summary + compact detail cue.
    // Never dump step lists, link pills, or fenced code blocks onto the feed card.
    let summaryHtml = "";
    if (!unblocks) {
      const summaryTxt = (typeof item.feed_summary === "string" && item.feed_summary.trim())
        ? item.feed_summary.trim()
        : (!isDuplicateBody ? bodyClean : "");
      if (summaryTxt) {
        summaryHtml = `<p class="body action-feed-body">${esc(summaryTxt)}</p>`;
      }
    }
    const cue = buildActionFeedCueText(item);
    const moreHtml = cue
      ? `<div class="action-feed-more"><span>${esc(cue)}</span><span class="action-feed-more-chev" aria-hidden="true">›</span></div>`
      : "";
    return `${unblocksHtml}${summaryHtml}${moreHtml}`;
  }

  // Tier 2 (Card Detail): full unclamped Unblocks, full body, and clean numbered steps (1. 2. 3. — NO checkboxes).
  const bodyHtml = !isDuplicateBody ? `<p class="body">${formatInline(bodyClean, item)}</p>` : "";
  const stepsHtml = steps.length
    ? `<ol class="action-steps-numbered" aria-label="Action steps">${steps.map((step, idx) =>
        `<li class="action-step-item"><span class="action-step-num" aria-hidden="true">${idx + 1}</span><span class="action-step-text">${esc(step)}</span></li>`
      ).join("")}</ol>`
    : "";
  return `${unblocksHtml}${bodyHtml}${stepsHtml}`;
}

function renderActionCard(item, isNew) {
  const meta = (item && item.action_meta && typeof item.action_meta === "object") ? item.action_meta : {};
  const hint = typeof meta.hint === "string" ? meta.hint.trim() : "";
  const code = esc(item.code);
  return `
    <article class="card tappable is-action ${item.urgency === 'urgent' ? 'is-urgent' : ''} ${isNew ? 'is-new-flash' : ''}" id="card-${code}" onclick="onCardTap(event, '${code}')">
      <div class="action-meta">
        ${ownerChipHtml(item.owner)}
        <span class="action-kind-pill">Action</span>
        ${hint ? `<span class="action-hint-pill">${esc(hint)}</span>` : ""}
        ${item.urgency === "urgent" ? '<span class="badge-urgent">Urgent</span>' : ""}
        ${renderRevPillHtml(item)}
        <span class="age">${esc(relAge(item.created_at))}</span>
      </div>
      ${item.subject ? `<h2 class="subject">${esc(item.subject)}</h2>` : ""}
      ${renderActionBodyHtml(item, false)}
      ${renderActionControls(item, false)}
      <div class="steer-box" id="steer-box-${code}">
        ${renderQuickSteerRow(item, false)}
        <textarea id="steer-in-${code}" rows="3" placeholder="Dictate or write how you want this handled…"></textarea>
        <div class="steer-attach-bar" id="steer-att-${code}"></div>
        <input id="steer-file-${code}" type="file" accept="image/*,.md,.markdown,.txt,text/markdown,text/plain" multiple style="display:none" onchange="handleSteerFileChange('${code}', this)" />
        <div class="steer-footer">
          <div class="steer-footer-left">
            <button class="steer-attach-btn" id="steer-attach-btn-${code}" type="button" aria-label="Attach image or file" title="Attach image or file" onclick="pickSteerFiles('${code}')">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>
            </button>
            <button class="btn-cancel" type="button" onclick="toggleSteer('${code}')">Cancel</button>
          </div>
          <button class="btn-steer-send" type="button" onclick="captureTap(event);sendSteer('${code}')">Send steer</button>
        </div>
      </div>
    </article>`;
}

let _prevDeckTotalCount = null;
let _pendingFocusBalanceQuote = false;

// HS228: Home has no drawers left; at Queue Zero we simply land on the Balance Deck quote.
// Activity is an overlay (System's first tab), so renderDeck defers this until Detail / System closes.
function collapseHomeDrawersAndFocusQuote() {
  if (typeof _bodyScrollLockY === "number") _bodyScrollLockY = 0;
  if (typeof window !== "undefined" && typeof window.scrollTo === "function") {
    window.scrollTo(0, 0);
  }
}

function renderDeck() {
  updateHeaderStatus();
  const isUrg = u => u === "urgent" ? 0 : 1;
  const ts = item => Date.parse(item.updated_at || item.created_at) || 0;
  const sorted = [...allItems].sort((a, b) => {
    const ur = isUrg(a.urgency) - isUrg(b.urgency);
    if (ur !== 0) return ur;
    return sortDir === "newest" ? (ts(b) - ts(a) || b.id - a.id) : (ts(a) - ts(b) || a.id - b.id);
  });
  const prevCount = _prevDeckTotalCount;
  _prevDeckTotalCount = allItems.length;
  if (prevCount !== null && prevCount > 0 && allItems.length === 0) {
    const dp = document.getElementById("detailPage");
    if ((dp && dp.classList.contains("open")) || (typeof isActivityPageOpen === "function" && isActivityPageOpen())) {
      _pendingFocusBalanceQuote = true;
    } else {
      _pendingFocusBalanceQuote = false;
      collapseHomeDrawersAndFocusQuote();
    }
  }
  if (reconcileActiveOwner() && document.getElementById("filters")) {
    renderFilters();
  }
  const shown = activeOwner === "all" ? sorted : sorted.filter(i => i.owner === activeOwner);
  const deck = document.getElementById("deck");
  if (!shown.length) {
    renderEmptyFamilyCard();
    return;
  }
  currentFamilyNote = null;
  currentClearBrow = null;
  const imgIcon = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="M21 15l-5-5L5 21"/></svg>`;
  const vidIcon = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polygon points="5 3 19 12 5 21 5 3"/></svg>`;
  const diagIcon = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/><path d="M10 6.5h4.5a3 3 0 0 1 3 3V14"/></svg>`;

  deck.innerHTML = shown.map(item => {
    const isNew = newlyArrivedCodes.has(item.code);
    // HS111: Dedicated Living Alert card (Urgent / Watch / Resolved)
    if (isAlertItem(item)) {
      return renderAlertCard(item, isNew);
    }
    // HS175: Dedicated Action card (4th Core Primitive — device-neutral human action)
    if (isActionItem(item)) {
      return renderActionCard(item, isNew);
    }
    // Compact slim Quick-Ack / FYI card
    if (item.kind === "notice" && !(item.options && item.options.length)) {
      return `
      <article class="card tappable is-notice ${isNew ? 'is-new-flash' : ''}" id="card-${esc(item.code)}" onclick="onCardTap(event, '${esc(item.code)}')">
        <div class="notice-main">
          <div class="notice-top">
            ${ownerChipHtml(item.owner)}
            <span class="notice-pill">FYI</span>
            ${renderRevPillHtml(item)}
            <span class="age">${relAge(item.created_at)}</span>
          </div>
          <p class="notice-text">${item.subject ? `<strong>${esc(item.subject)}</strong> — ` : ''}${formatInline(item.body, item)}</p>
        </div>
        <button class="btn-ack" type="button" onclick="event.stopPropagation();captureTap(event);decide('${esc(item.code)}','ack')">✓ Got it</button>
        ${skillRefFooterHtml(item)}
      </article>`;
    }

    const mediaItems = item.media_items || [];
    const mc = mediaItems.length || item.media_count || 0;
    const hasVid = mediaItems.some(m => m.type === "video");
    const hasDiag = mediaItems.some(m => m.type === "diagram");
    const links = item.links || [];
    const isProj = lk => lk.kind === "project" || /linear\.app\/[^/]+\/project\//i.test(lk.url || "");
    const projLinks = links.filter(isProj);
    const childLinks = links.filter(lk => !isProj(lk));
    const visualLabel = mc > 1
      ? `${mc} visuals`
      : (hasVid ? 'Video' : (hasDiag ? 'Diagram' : 'Visual'));
    const visualSvg = hasVid ? vidIcon : (hasDiag ? diagIcon : imgIcon);

    const visibleFrontLinks = projLinks.length ? projLinks.slice(0, 2) : [];
    const hiddenProjCount = Math.max(0, projLinks.length - 2);
    const linkPills = visibleFrontLinks.map(lk => {
      const p = isProj(lk);
      const lbl = formatLinkLabel(lk, p);
      return `<a class="link-chip ${p ? 'is-project' : ''}" href="${esc(lk.url)}" title="${esc(lbl)}" target="_blank" rel="noopener noreferrer" onclick="event.stopPropagation()">${linkIcon(lk)}<span class="link-lbl">${esc(lbl)}</span></a>`;
    }).join("");
    const extraParts = [];
    if (hiddenProjCount > 0) extraParts.push(`+${hiddenProjCount} ${hiddenProjCount === 1 ? 'project' : 'projects'}`);
    if (childLinks.length > 0) extraParts.push(`${childLinks.length} ${childLinks.length === 1 ? 'link' : 'links'}`);
    const extraPill = extraParts.length ? `<span class="meta-pill">${extraParts.join(" · ")}</span>` : '';
    const hintHtml = mc > 0 ? `<div class="ctx-hint has-visual">${visualSvg} ${visualLabel}</div>` : '';

    return `
    <article class="card tappable ${item.urgency === 'urgent' ? 'is-urgent' : ''} ${isNew ? 'is-new-flash' : ''}" id="card-${esc(item.code)}" onclick="onCardTap(event, '${esc(item.code)}')">
      <div class="meta">
        ${ownerChipHtml(item.owner)}
        ${item.urgency === "urgent" ? '<span class="badge-urgent">Urgent</span>' : ''}
        ${renderRevPillHtml(item)}
        <span class="age">${relAge(item.created_at)}</span>
      </div>
      ${item.subject ? `<h2 class="subject">${esc(item.subject)}</h2>` : ''}
      <p class="body">${formatInline(item.body, item)}</p>
      ${(hintHtml || linkPills || extraPill) ? `<div class="hints-row">${hintHtml}${linkPills}${extraPill}</div>` : '<div style="height:2px"></div>'}
      ${renderActionControls(item, false)}
      ${skillRefFooterHtml(item)}
      <div class="steer-box" id="steer-box-${esc(item.code)}">
        ${renderQuickSteerRow(item, false)}
        <textarea id="steer-in-${esc(item.code)}" rows="3" placeholder="Dictate or write how you want this handled…"></textarea>
        <div class="steer-attach-bar" id="steer-att-${esc(item.code)}"></div>
        <input id="steer-file-${esc(item.code)}" type="file" accept="image/*,.md,.markdown,.txt,text/markdown,text/plain" multiple style="display:none" onchange="handleSteerFileChange('${esc(item.code)}', this)" />
        <div class="steer-footer">
          <div class="steer-footer-left">
            <button class="steer-attach-btn" id="steer-attach-btn-${esc(item.code)}" type="button" aria-label="Attach image or file" title="Attach image or file" onclick="pickSteerFiles('${esc(item.code)}')">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>
            </button>
            <button class="btn-cancel" type="button" onclick="toggleSteer('${esc(item.code)}')">Cancel</button>
          </div>
          <button class="btn-steer-send" type="button" onclick="captureTap(event);sendSteer('${esc(item.code)}')">Send steer</button>
        </div>
      </div>
    </article>`;
  }).join("");

  shown.forEach(item => {
    const ta = document.getElementById("steer-in-" + item.code);
    if (ta) {
      ta.addEventListener("input", () => {
        ta.style.height = "auto";
        ta.style.height = Math.min(260, Math.max(96, ta.scrollHeight)) + "px";
      });
      bindSteerInput(ta, item.code, () => sendSteer(item.code));
    }
    if ((steerAttachments[item.code] || []).length || (steerLinks[item.code] || []).length) renderSteerAttachments(item.code);
  });
}

// A finished catch-up rollup linked to a skill-backed catch-up request carries a persisted
// `skill_ref`: one quiet hairline link to that related playbook's Inspector. Every other card renders nothing extra.
const SKILL_REF_OWNER_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/;
const SKILL_REF_SLUG_RE = /^[a-z0-9][a-z0-9._-]{0,63}$/;
function skillRefOf(item) {
  const ref = item && item.skill_ref;
  if (!ref || typeof ref !== "object") return null;
  const owner = String(ref.owner || ""), id = String(ref.id || ""), label = String(ref.label || ref.id || "");
  if (owner !== item.owner || !SKILL_REF_OWNER_RE.test(owner) || !SKILL_REF_SLUG_RE.test(id) || !SKILL_REF_SLUG_RE.test(label)) return null;
  return { owner, id, label };
}

function skillRefFooterHtml(item) {
  const ref = skillRefOf(item);
  if (!ref) return "";
  return `<button class="skill-ref" type="button" data-skill-owner="${esc(ref.owner)}" data-skill-id="${esc(ref.id)}" onclick="openSkillRef(event, this)">
    <span class="skill-ref-src">Related playbook · <code>${esc(ref.label)}</code></span><span class="skill-ref-go">Inspect &amp; steer ›</span></button>`;
}

async function openSkillRef(ev, el) {
  if (ev) { ev.stopPropagation(); ev.preventDefault(); }
  const owner = String(el && el.dataset ? el.dataset.skillOwner || "" : "");
  const id = String(el && el.dataset ? el.dataset.skillId || "" : "");
  if (!SKILL_REF_OWNER_RE.test(owner) || !SKILL_REF_SLUG_RE.test(id) || typeof openRoutineInspector !== "function") return;
  // The Inspector reads the routine from the last /api/system payload; fetch one if it is missing.
  if (!_routineFromSystem(owner, id) && typeof refreshSystemDot === "function") await refreshSystemDot();
  if (!_routineFromSystem(owner, id)) {
    toast("That playbook isn't reporting right now");
    return;
  }
  openRoutineInspector(owner, id);
}

function onCardTap(event, code) {
  if (event.target.closest("a, button, textarea, input, .steer-box, .actions, .option-stack, .secondary-bar, .notice-action-row, .alert-action-row, .action-card-controls, .code-copy-btn")) return;
  openDetail(code);
}

const BODY_FOLD_CHARS = 360;
const BODY_FOLD_LINES = 5;
const BODY_FOLD_LIST_ITEMS = 2;

function renderFencedCodeBlock(codeLines, rawLang, labelOverride = "") {
  const langClean = String(rawLang || "").trim().toLowerCase().replace(/[^a-z0-9_+.-]/g, "").slice(0, 24);
  const isCopyText = langClean === "copy" || langClean === "text" || langClean === "txt" || langClean === "plain";
  const label = String(labelOverride || "").trim() || (langClean === "copy" ? "Copy" : (langClean || "Snippet"));
  const modeCls = isCopyText ? "is-copy" : "is-scroll";
  const body = esc(codeLines.join("\n"));
  return `<div class="code-block ${modeCls}">` +
    `<div class="code-block-bar"><span class="code-block-lang">${esc(label)}</span>` +
    `<button class="code-copy-btn" type="button" onclick="copyCodeBlock(event, this)">${COPY_ICON}<span>Copy</span></button></div>` +
    `<pre class="ctx-pre"><code>${body}</code></pre></div>`;
}

function renderBodyHtml(raw, item = null) {
  const text = (raw || "").trim();
  if (!text) return "";
  const lines = text.split(/\r?\n/);
  const out = [];
  let inCode = false, codeBuf = [], codeLang = "", codeIndent = 0;
  let listMode = null; // "ul" | "ol"
  let listItems = []; // [{ html, subs: [] }]
  let listStart = 1; // an ordered list split by a code fence keeps counting (`3.` stays 3)
  const flushList = () => {
    if (!listItems.length) return;
    const tag = listMode === "ol" ? "ol" : "ul";
    const cls = listMode === "ol" ? "body-ol" : "body-list";
    const start = listMode === "ol" && listStart > 1 ? ` start="${listStart}"` : "";
    const inner = listItems.map(li => {
      const subHtml = li.subs.length
        ? `<ul class="body-list is-nested">${li.subs.map(s => `<li>${s}</li>`).join("")}</ul>`
        : "";
      return `<li>${li.html}${subHtml}</li>`;
    }).join("");
    out.push(`<${tag} class="${cls}"${start}>${inner}</${tag}>`);
    listItems = [];
    listMode = null;
  };
  for (const rawLine of lines) {
    const trimmed = rawLine.trim();
    if (trimmed.startsWith("```")) {
      flushList();
      if (inCode) {
        out.push(renderFencedCodeBlock(codeBuf, codeLang));
        codeBuf = [];
        codeLang = "";
        inCode = false;
      } else {
        inCode = true;
        codeLang = trimmed.slice(3).trim().split(/\s+/)[0] || "";
        codeIndent = rawLine.length - rawLine.trimStart().length;
      }
      continue;
    }
    // A fence nested in a list item drops the item's indent so the code sits flush.
    if (inCode) { codeBuf.push(rawLine.replace(new RegExp(`^ {0,${codeIndent}}`), "")); continue; }
    if (!trimmed) { flushList(); continue; }
    const indent = rawLine.length - rawLine.trimStart().length;
    const mBullet = trimmed.match(/^(?:[-•*])\s+(.+)$/);
    const mNum = trimmed.match(/^(\d+)\.\s+(.+)$/);
    if (mBullet) {
      if (indent >= 2 && listItems.length > 0) {
        listItems[listItems.length - 1].subs.push(formatInline(mBullet[1], item));
      } else {
        if (listMode && listMode !== "ul") flushList();
        listMode = "ul";
        listItems.push({ html: formatInline(mBullet[1], item), subs: [] });
      }
      continue;
    }
    if (mNum) {
      if (listMode && listMode !== "ol") flushList();
      if (!listItems.length) listStart = Math.min(Number(mNum[1]), 9999);
      listMode = "ol";
      listItems.push({ html: formatInline(mNum[2], item), subs: [] });
      continue;
    }
    flushList();
    const mMdH = trimmed.match(/^(#{1,4})\s+(.+)$/);
    const mBoldH = !mMdH && trimmed.length <= 96 && /^\*\*[^*]+\*\*:?$/.test(trimmed);
    if (mMdH) {
      out.push(`<div class="body-h is-h${mMdH[1].length}">${formatInline(mMdH[2], item)}</div>`);
    } else if (mBoldH) {
      const innerH = trimmed.replace(/^\*\*/, "").replace(/:?\*\*:?$/, "");
      out.push(`<div class="body-h">${formatInline(innerH, item)}</div>`);
    } else {
      out.push(`<p class="body-p">${formatInline(trimmed, item)}</p>`);
    }
  }
  flushList();
  if (codeBuf.length) out.push(renderFencedCodeBlock(codeBuf, codeLang));
  return out.join("");
}

function _buildBodyPreview(text) {
  const lines = text.split(/\r?\n/).map(l => l.trim()).filter(Boolean);
  if (!lines.length) return "";
  let lead = lines[0].replace(/^#{1,4}\s+/, "").replace(/^(?:[-•*]|\d+\.)\s+/, "");
  if (lead.length > 220) {
    const cut = lead.slice(0, 220);
    const sp = cut.lastIndexOf(" ");
    return (sp > 140 ? cut.slice(0, sp) : cut).trimEnd() + "…";
  }
  // Trim dangling colon when folding away following bullets so the 2-line deck reads cleanly
  return lead.replace(/:(\s*\*\*)$/, ".$1").replace(/:$/, ".");
}

function renderBodyBlockHtml(raw, item = null) {
  const text = (raw || "").trim();
  if (!text) return { html: "", folded: false };
  const lines = text.split(/\r?\n/).filter(l => l.trim().length > 0);
  const listCount = lines.filter(l => /^\s*(?:[-•*]|\d+\.)\s+/.test(l)).length;
  const shouldFold =
    text.length > BODY_FOLD_CHARS ||
    lines.length > BODY_FOLD_LINES ||
    (listCount >= BODY_FOLD_LIST_ITEMS && text.length > 200);
  if (!shouldFold) {
    return { html: `<div class="detail-body">${renderBodyHtml(text, item)}</div>`, folded: false };
  }
  const previewText = _buildBodyPreview(text);
  const expandLabel = listCount >= 2
    ? `Read full note (${listCount} points)`
    : `Read full note (${_formatCharSize(text.length)})`;
  return {
    folded: true,
    html: `
      <div class="detail-body is-collapsible">
        <div class="body-preview" id="detailBodyPreview">${renderBodyHtml(previewText, item)}</div>
        <div class="body-full" id="detailBodyFull" hidden>${renderBodyHtml(text, item)}</div>
        <button class="body-expand-btn" id="detailBodyToggle" type="button" aria-expanded="false" data-label="${esc(expandLabel)}" onclick="toggleDetailBody(this)">${esc(expandLabel)} ▾</button>
      </div>`,
  };
}

function toggleDetailBody(btn) {
  const full = document.getElementById("detailBodyFull");
  const prev = document.getElementById("detailBodyPreview");
  if (!full || !btn) return;
  const expanding = !!full.hidden;
  full.hidden = !expanding;
  if (prev) prev.hidden = expanding;
  btn.setAttribute("aria-expanded", expanding ? "true" : "false");
  const lbl = btn.dataset.label || "Read full note";
  btn.textContent = expanding ? "Hide full note ▴" : `${lbl} ▾`;
}

function renderContextHtml(raw, item = null) {
  const text = (raw || "").trim();
  if (!text) return '<p class="ctx-p">No extra background attached to this item.</p>';
  const lines = text.split(/\r?\n/);
  let out = [], bullets = [], quoteLines = [], inCode = false, codeBuf = [], codeLang = "";
  const flushBullets = () => {
    if (!bullets.length) return;
    out.push(`<ul class="ctx-list">${bullets.join("")}</ul>`);
    bullets = [];
  };
  const flushQuotes = () => {
    if (!quoteLines.length) return;
    const paras = [];
    let cur = [];
    for (const qLine of quoteLines) {
      if (!qLine) {
        if (cur.length) {
          paras.push(`<p class="ctx-quote-p">${cur.map((l) => formatInline(l, item)).join("<br>")}</p>`);
          cur = [];
        }
      } else {
        cur.push(qLine);
      }
    }
    if (cur.length) {
      paras.push(`<p class="ctx-quote-p">${cur.map((l) => formatInline(l, item)).join("<br>")}</p>`);
    }
    if (paras.length) {
      out.push(`<blockquote class="ctx-quote">${paras.join("")}</blockquote>`);
    }
    quoteLines = [];
  };
  for (const rawLine of lines) {
    const trimmed = rawLine.trim();
    if (trimmed.startsWith("```")) {
      flushBullets();
      flushQuotes();
      if (inCode) {
        out.push(renderFencedCodeBlock(codeBuf, codeLang));
        codeBuf = [];
        codeLang = "";
        inCode = false;
      } else {
        inCode = true;
        codeLang = trimmed.slice(3).trim().split(/\s+/)[0] || "";
      }
      continue;
    }
    if (inCode) { codeBuf.push(rawLine); continue; }
    if (!trimmed) { flushBullets(); flushQuotes(); continue; }
    const quoteMatch = trimmed.match(/^>[ \t]?(.*)$/);
    if (quoteMatch) {
      flushBullets();
      quoteLines.push(quoteMatch[1].trim());
      continue;
    }
    flushQuotes();
    if (/^#{1,3}\s+/.test(trimmed)) {
      flushBullets();
      out.push(`<div class="ctx-h">${formatInline(trimmed.replace(/^#{1,3}\s+/, ""), item)}</div>`);
    } else if (/^[•\-*]\s+/.test(trimmed)) {
      const clean = trimmed.replace(/^[•\-*]\s+/, "");
      const kv = clean.match(/^([^:]{2,34}):\s+(.+)$/);
      if (kv) {
        bullets.push(`<li class="ctx-row"><span class="ctx-key">${esc(kv[1])}</span><span class="ctx-val">${formatInline(kv[2], item)}</span></li>`);
      } else {
        bullets.push(`<li class="ctx-row"><span class="ctx-val">${formatInline(clean, item)}</span></li>`);
      }
    } else {
      flushBullets();
      out.push(`<p class="ctx-p">${formatInline(trimmed, item)}</p>`);
    }
  }
  flushBullets();
  flushQuotes();
  if (codeBuf.length) out.push(renderFencedCodeBlock(codeBuf, codeLang));
  return out.join("");
}

const CTX_COLLAPSE_CHARS = 700;
const CTX_COLLAPSE_LINES = 14;
const CTX_CODE_COLLAPSE_CHARS = 280;
const CTX_DISPLAY_MAX_CHARS = 12000;

function _formatCharSize(n) {
  if (n >= 10000) return `${(n / 1024).toFixed(1)} KB`;
  return `${n.toLocaleString()} chars`;
}

function _contextHasLargeCodeOrJson(text) {
  const lines = text.split(/\r?\n/);
  let inCode = false, codeChars = 0, codeLines = 0;
  let jsonLines = 0, jsonChars = 0, inJson = false;
  for (const rawLine of lines) {
    const t = rawLine.trim();
    if (t.startsWith("```")) {
      if (inCode) {
        if (codeChars >= CTX_CODE_COLLAPSE_CHARS || codeLines >= 8) return true;
        inCode = false; codeChars = 0; codeLines = 0;
      } else {
        inCode = true; codeChars = 0; codeLines = 0;
      }
      continue;
    }
    if (inCode) {
      codeChars += rawLine.length + 1;
      codeLines++;
      if (codeChars >= CTX_CODE_COLLAPSE_CHARS || codeLines >= 8) return true;
      continue;
    }
    const startsJson = (t.startsWith("{") || (t.startsWith("[") && !t.includes("](")));
    const looksJsonLine = startsJson || t.startsWith("}") || t.startsWith("]") || /^"[^"]+"\s*:/.test(t);
    if (startsJson || (inJson && looksJsonLine)) {
      inJson = true;
      jsonLines++;
      jsonChars += rawLine.length + 1;
      if ((jsonLines >= 4 && jsonChars >= 240) || jsonChars >= CTX_CODE_COLLAPSE_CHARS) return true;
    } else {
      inJson = false; jsonLines = 0; jsonChars = 0;
    }
  }
  return false;
}

function _buildContextPreview(text) {
  const lines = text.split(/\r?\n/);
  const kept = [];
  let total = 0;
  let inCode = false;
  for (const rawLine of lines) {
    const t = rawLine.trim();
    if (t.startsWith("```")) { inCode = !inCode; break; }
    if (inCode) continue;
    if (!t) continue;
    if (t.startsWith("{") || (t.startsWith("[") && !t.includes("](")) || /^"[^"]+"\s*:/.test(t)) break;
    const slice = (total + t.length > 260) ? (t.slice(0, Math.max(40, 260 - total)).trimEnd() + "…") : t;
    kept.push(slice);
    total += slice.length;
    if (kept.length >= 4 || total >= 240) break;
  }
  return kept.join("\n");
}

function renderContextBlockHtml(raw, item = null, compactCollapse = false) {
  const text = (raw || "").trim();
  if (!text) {
    return `<div class="ctx-block"><div class="ctx-label">Context</div><p class="ctx-p">No extra background attached to this item.</p></div>`;
  }
  const totalChars = Math.max(text.length, Number((item && item.context_total_chars) || 0));
  const isDisplayTrunc = text.length > CTX_DISPLAY_MAX_CHARS || !!(item && item.context_truncated);
  const displayText = text.length > CTX_DISPLAY_MAX_CHARS ? text.slice(0, CTX_DISPLAY_MAX_CHARS) : text;
  const lineCount = text.split(/\r?\n/).length;
  const shouldCollapse =
    compactCollapse ||
    isDisplayTrunc ||
    text.length > CTX_COLLAPSE_CHARS ||
    lineCount > CTX_COLLAPSE_LINES ||
    _contextHasLargeCodeOrJson(text);
  const truncNoteHtml = isDisplayTrunc
    ? `<p class="ctx-trunc-note">Showing first ${displayText.length.toLocaleString()} of ${totalChars.toLocaleString()} chars — open the linked GitHub PR or artifact for full details.</p>`
    : "";
  if (!shouldCollapse) {
    return `<div class="ctx-block"><div class="ctx-label">Context</div>${renderContextHtml(displayText, item)}</div>`;
  }
  const sizeLabel = _formatCharSize(totalChars);
  if (compactCollapse && !isDisplayTrunc && text.length <= CTX_COLLAPSE_CHARS) {
    return `
      <div class="ctx-block is-collapsible is-compact">
        <div class="ctx-compact-bar">
          <div class="ctx-label">Context · ${esc(sizeLabel)}</div>
          <button class="ctx-expand-btn" id="detailCtxToggle" type="button" aria-expanded="false" data-size-label="${esc(sizeLabel)}" data-compact="1" onclick="toggleDetailContext(this)">Show details ▾</button>
        </div>
        <div class="ctx-full-body" id="detailCtxFull" hidden style="margin-top:10px">${renderContextHtml(displayText, item)}${truncNoteHtml}</div>
      </div>`;
  }
  const previewText = _buildContextPreview(displayText);
  const previewHtml = previewText
    ? renderContextHtml(previewText, item)
    : `<p class="ctx-p">Detailed structured payload (${esc(sizeLabel)}) collapsed so reply options stay reachable.</p>`;
  return `
    <div class="ctx-block is-collapsible">
      <div class="ctx-label">Context</div>
      <div class="ctx-preview" id="detailCtxPreview">${previewHtml}</div>
      <div class="ctx-full-body" id="detailCtxFull" hidden>${renderContextHtml(displayText, item)}${truncNoteHtml}</div>
      <button class="ctx-expand-btn" id="detailCtxToggle" type="button" aria-expanded="false" data-size-label="${esc(sizeLabel)}" onclick="toggleDetailContext(this)">Show full details (${esc(sizeLabel)}) ▾</button>
    </div>`;
}

function toggleDetailContext(btn) {
  const full = document.getElementById("detailCtxFull");
  const prev = document.getElementById("detailCtxPreview");
  if (!full || !btn) return;
  const expanding = !!full.hidden;
  full.hidden = !expanding;
  if (prev) prev.hidden = expanding;
  btn.setAttribute("aria-expanded", expanding ? "true" : "false");
  if (btn.dataset.compact === "1") {
    btn.textContent = expanding ? "Hide details ▴" : "Show details ▾";
    return;
  }
  const sz = btn.dataset.sizeLabel || "";
  btn.textContent = expanding
    ? "Hide full details ▴"
    : `Show full details${sz ? ` (${sz})` : ""} ▾`;
}
