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

// Filtering the deck to one workspace aims an empty composer at it too (never over a draft or a chosen tag's text).
function syncComposerToFilter(owner) {
  if (!owner || owner === "all" || typeof selectedDumpOwner === "undefined") return;
  if (!WORKSPACE_LIST.some(w => w && w.id === owner)) return;
  const inp = document.getElementById("dumpInput");
  const busy = (inp && inp.value.trim()) || (typeof dumpAttachments !== "undefined" && dumpAttachments.length)
    || (typeof dumpLinks !== "undefined" && dumpLinks.length);
  if (busy || selectedDumpOwner === owner) return;
  selectedDumpOwner = owner;
  if (typeof syncComposer === "function") syncComposer({ saveDraft: false });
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
    const sortHint = isActive ? `, ${sortDir === "newest" ? "newest" : "oldest"} first. Tap again to reverse` : "";
    const chip = `<button class="chip${sys ? " is-system" : ""}${isActive ? " active" : ""}" type="button" aria-pressed="${isActive ? "true" : "false"}" aria-label="${esc(base + sortHint)}" data-owner="${esc(o)}">${sys ? ownerMarkHtml(o, label) : esc(label)}</button>`;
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
        syncComposerToFilter(activeOwner);
      }
      renderFilters();
      renderDeck();
    };
  });
}

// Card view-models are shared with Herdr Desktop (steer_core.js).
function sortOptions(rawOpts) { return window.SteerCore.sortOptions(rawOpts); }

function parseOptionDisplay(o) { return window.SteerCore.parseOptionDisplay(o); }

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
function intentIconHtml(intent) {
  return window.SteerCore.intentIconSvg(intent);
}

function providerMarkHtml(row, options = {}) {
  return modelMarkHtml(window.SteerCore.providerMark(row, options));
}

/** A SteerCore mark ({ key, word, effort }) as markup: logo, model name, reasoning level. */
function modelMarkHtml(mark) {
  if (!mark) return "";
  const word = mark.word ? `<span class="prov-word">${esc(mark.word)}</span>` : "";
  const effort = mark.word && mark.effort ? `<span class="prov-effort">${esc(mark.effort)}</span>` : "";
  return `<span class="prov-mark-wrap" role="img" aria-label="${esc(mark.label)}" title="${esc(mark.label)}">${window.SteerCore.providerMarkSvg(mark.key, "prov-mark", mark)}${word}${effort}</span>`;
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

/** ✓ Got it: a reply typed in this card's own open dock is sent as that reply, never dropped for a bare ack. */
function ackCard(code) {
  const st = typeof replyDock !== "undefined" && replyDock && replyDock.code === code && replyDock.mode !== "followup" ? replyDock : null;
  const ta = st && st.dock.querySelector("textarea");
  if (ta && (ta.value.trim() || (steerAttachments[code] || []).length || (steerLinks[code] || []).length)) return submitReplyDock();
  return decide(code, "ack");
}

/** The chip `id` for a card, rebuilt from SteerCore at tap time (the stage and theme are read fresh). */
function quickSteerChip(item, id) {
  if (!item) return null;
  return window.SteerCore.quickSteerChips(item, quickSteerThemeOpts()).find(x => x.id === id) || null;
}

// One Quick-Steer strip, above the reply dock's pill on Home and in Detail: SteerCore.quickSteerChips(item) decides
// the chips (slot 3 is 2nd opinion, then Stress-test, then nothing); each word leads with its 12px mono intent shape.
function renderQuickSteerRow(item, inDetail) {
  const chips = window.SteerCore.quickSteerChips(item);
  if (!chips.length) return "";
  return `<div class="qsteer-row ctx-chips">${chips.map(ch => `<button class="qsteer-chip" type="button" data-qsteer="${esc(ch.id)}"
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
  if (typeof closeReplyDock === "function") closeReplyDock({ restoreFocus: false });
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
}

// Steer… / Reply raise the card's reply dock (reply_dock.js): data-* only, wired by one delegated listener.
function replyBtnHtml(item, cls, word, label = word) {
  return `<button class="${cls}" type="button" data-reply-code="${esc(item.code)}" data-reply-mode="${word === "Reply" ? "reply" : "steer"}" aria-expanded="false">${label}</button>`;
}

// The Rec pill rides with the label's last word (nowrap) so it never wraps onto an orphan line.
function optLabelHtml(label, isRec) {
  const text = String(label || "");
  const recTag = '<span class="opt-rec-tag">Rec</span>';
  if (!isRec) return esc(text);
  const cut = text.trimEnd().lastIndexOf(" ");
  const head = cut >= 0 ? text.slice(0, cut + 1) : "";
  const tail = cut >= 0 ? text.trimEnd().slice(cut + 1) : text.trimEnd();
  // A very long last word (a URL) may still wrap; only short words are glued to the pill.
  if (tail.length > 24) return `${esc(text)}${recTag}`;
  return `${esc(head)}<span class="opt-rec-tail">${esc(tail)}${recTag}</span>`;
}

function renderActionControls(item, inDetail) {
  const opts = sortOptions(item.options);
  const isStale = (Date.now() - Date.parse(item.created_at)) / 3600000 >= 48;
  const staleRefreshBtn = (!inDetail && isStale)
    ? `<button class="btn-refresh-stale" type="button" data-qsteer="fresh" data-qsteer-code="${esc(item.code)}">${intentIconHtml("freshness")}Refresh</button>`
    : '';
  if (opts.length) {
    const rows = opts.map((o, idx) => {
      const d = parseOptionDisplay(o);
      return `<button class="opt-btn ${d.isRec ? 'is-rec' : ''}" type="button" onclick="chooseOption(event, '${esc(item.code)}', ${idx})">
        <span class="opt-key">${esc(o.key)}</span>
        <span class="opt-lbl"><span class="opt-lbl-text">${optLabelHtml(d.cleanLabel, d.isRec)}</span>${d.detail ? `<span class="opt-detail-sub">${esc(d.detail)}</span>` : ''}</span>
      </button>`;
    }).join("");
    return `<div class="option-stack">${rows}</div>
      <div class="secondary-bar">
        ${replyBtnHtml(item, "btn-steer-full", "Steer", "Steer…")}
        ${staleRefreshBtn}
        ${inDetail ? '' : `<button class="btn-snooze" type="button" aria-label="Snooze" data-code="${esc(item.code)}" onclick="openSnooze(this.dataset.code)">${CLOCK_ICON} Snooze</button>`}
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
      ${replyBtnHtml(item, "btn btn-reply", "Reply")}
    </div>`;
  }
  if (item.kind === "notice") {
    return `<div class="notice-action-row">
      <button class="btn btn-approve btn-notice-ack" type="button" onclick="captureTap(event);ackCard('${esc(item.code)}')">✓ Got it</button>
      ${replyBtnHtml(item, "btn btn-reply", "Reply")}
    </div>`;
  }
  return `<div class="actions">
    <button class="btn btn-approve" type="button" onclick="captureTap(event);decide('${esc(item.code)}','yes')">
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>
      Yes
    </button>
    <button class="btn btn-no" type="button" onclick="captureTap(event);decide('${esc(item.code)}','no')">No</button>
    ${replyBtnHtml(item, "btn btn-steer", "Steer")}
    ${inDetail ? '' : `<button class="btn-snooze" type="button" aria-label="Snooze" data-code="${esc(item.code)}" onclick="openSnooze(this.dataset.code)">${CLOCK_ICON}</button>`}
  </div>`;
}

/* ---- Inline Brand-Icon Text Enrichment (Linear issues, GitHub PRs, Sentry, etc.) ---- */
function formatInline(raw, item = null) {
  const links = (item && item.links) || [];
  const enrich = (item && item.owner && Object.hasOwn(WORKSPACE_ENRICHMENT, item.owner) && WORKSPACE_ENRICHMENT[item.owner]) || null;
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
function isAlertItem(item) { return window.SteerCore.isAlertItem(item); }

/* Sentry closeout is one optional adapter: provider-agnostic `steer alert` cards (source "monitor") never show it. */
function isSentryAlert(meta) {
  const src = String((meta && meta.source) || "sentry").toLowerCase();
  return src === "sentry" || src === "incident-watch";
}

/* A `steer alert` monitor card that is still open: `quiet` alone says whether it needs the operator. */
function isOpenMonitorAlert(meta) {
  return Boolean(meta && meta.source === "monitor") && alertSeverityInfo(meta).key !== "resolved";
}

// A closeout is (workspace, code). A card whose stored code storedCardCode refuses, or with no workspace,
// could send nothing, so the deck card and Detail leave "Ask agent to close" out.
function canAskAlertCloseout(item) {
  return Boolean(item && window.SteerCore.storedCardCode(item.code) && typeof item.owner === "string" && item.owner);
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

function alertSeverityInfo(meta) { return window.SteerCore.alertSeverityInfo(meta); }
/** An alert's one tag: its severity, in the severity's colour. Read aloud it names the kind too ("Watch alert"). */
function alertTagHtml(sev) {
  const name = esc(`${sev.label} alert`);
  return `<span class="alert-sev-badge is-${sev.key}" role="img" aria-label="${name}" title="${name}">${esc(sev.label)}</span>`;
}

function alertOwnerStatus(meta, item) {
  const who = String((meta && meta.owner_label) || (meta && meta.owner_role) || ownerName(item.owner));
  const sev = alertSeverityInfo(meta).key;
  const hasBreakdown = !!(meta && meta.breakdown && typeof meta.breakdown === "object" && String(meta.breakdown.body || "").trim());
  const ws = String((meta && meta.wake_status) || "").toLowerCase();
  if (sev === "resolved" || ws === "resolved") return { who, state: "Resolved", cls: "is-resolved" };
  if (isOpenMonitorAlert(meta)) {
    if (meta.alert_key === "host-pressure" && ws === "queued") return { who, state: "Working on it", cls: "" };
    return { who, state: meta.quiet ? "Nothing needed" : "Needs you", cls: "" };
  }
  if (hasBreakdown || ws === "breakdown_posted") return { who, state: "Breakdown posted", cls: "is-posted" };
  if (ws === "quota_exhausted") return { who, state: "Quota at 100%", cls: "is-urgent" };
  if (ws === "breaker") return { who, state: "Auto-wake paused", cls: "" };
  if (ws === "woken" || ws === "delivered" || ws === "uncertain" || ws === "investigating") {
    return { who, state: "Investigating", cls: "" };
  }
  return { who, state: "Monitoring", cls: "" };
}

function alertMetricsParts(meta, includeFirstSeen = false) {
  return window.SteerCore.alertMetricsParts(meta, includeFirstSeen, (iso, first) => {
    const t = formatAlertPtTime(iso, first);
    return t ? `${first ? "First" : "Last"} seen ${t}` : "";
  });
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
    const byWhen = bd.updated_at ? formatAlertPtTime(bd.updated_at, true) : "";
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
  const wokePt = meta && meta.woke_at ? formatAlertPtTime(meta.woke_at, true) : "";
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
        ${isOpenMonitorAlert(meta) ? "" : `<span class="alert-breakdown-by">${esc(sev === "resolved" ? "Resolved" : "Awaiting triage")}</span>`}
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
    const when = formatAlertPtTime(ev.at, true) || "";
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
        <div class="card-tags">
          ${ownerChipHtml(item.owner)}
          ${providerMarkHtml(item, { showLegacy: false })}
          ${playbookTagHtml(item, { withDot: true })}
          ${alertTagHtml(sev)}
        </div>
        <span class="age">${esc(relAge(tsDisplay))}</span>
      </div>
      ${item.subject ? `<h2 class="alert-subject">${esc(item.subject)}</h2>` : ''}
      ${(metricsHtml || sentryChip) ? `<div class="alert-metrics-row">${metricsHtml}${sentryChip}</div>` : ''}
      <div class="alert-owner-row">
        <span class="alert-owner-pill ${ownerSt.cls}"><span class="alert-owner-dot" aria-hidden="true"></span>${esc(ownerSt.who)} · ${esc(ownerSt.state)}</span>
      </div>
      ${renderAlertBreakdownHtml(item, meta, false)}
      <div class="alert-action-row">
        <button class="btn btn-approve btn-notice-ack" type="button" onclick="captureTap(event);ackCard('${code}')">✓ Got it</button>
        ${replyBtnHtml(item, "btn btn-reply", "Reply")}
        <button class="btn btn-reply-icon" type="button" aria-label="Snooze" data-code="${code}" onclick="openSnooze(this.dataset.code)">${CLOCK_ICON}</button>
      </div>
      ${sev.key !== "resolved" && isSentryAlert(meta) && canAskAlertCloseout(item) ? `<div class="alert-closeout-bar"><button class="btn-alert-closeout" type="button" data-code="${code}" data-owner="${esc(item.owner || "")}" onclick="event.stopPropagation();requestSentryCloseout(this.dataset.code, this, this.dataset.owner)">Ask agent to close in Sentry</button></div>` : ""}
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
  return window.SteerCore.buildActionFeedCue(item);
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
        <div class="card-tags">
          ${ownerChipHtml(item.owner)}
          ${providerMarkHtml(item, { showLegacy: false })}
          ${playbookTagHtml(item, { withDot: true })}
          <span class="tag-pair"><span class="action-kind-pill">Action</span>${hint ? `<span class="action-hint-pill">${esc(hint)}</span>` : ""}</span>
          ${item.urgency === "urgent" ? '<span class="badge-urgent">Urgent</span>' : ""}
          ${renderRevPillHtml(item)}
        </div>
        <span class="age">${esc(relAge(item.created_at))}</span>
      </div>
      ${item.subject ? `<h2 class="subject">${esc(item.subject)}</h2>` : ""}
      ${renderActionBodyHtml(item, false)}
      ${renderActionControls(item, false)}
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

// Most 10 s polls change nothing. Writing the same cards back would still rebuild every node: a press or a text
// selection is dropped and every image is laid out again. So the deck is left alone when the new markup equals what
// was last painted AND nothing has touched it since: the observer sees any other writer (the empty card, a sign-out).
// #deck's own attributes are not its cards: every poll sets aria-busy on it (paintDeckRefreshing).
let _deckPaint = null; // { deck, html, watch, note, touched }
function paintDeck(deck, html) {
  const p = _deckPaint;
  if (p) p.note(p.watch.takeRecords());
  if (p && p.deck === deck && p.html === html && !p.touched) return false;
  if (p) p.watch.disconnect();
  _deckPaint = null;
  deck.innerHTML = html;
  if (typeof MutationObserver === "undefined") return true;
  const next = { deck, html, touched: false };
  next.note = recs => { if (recs.some(r => r.type !== "attributes" || r.target !== deck)) next.touched = true; };
  next.watch = new MutationObserver(next.note);
  next.watch.observe(deck, { childList: true, subtree: true, attributes: true, characterData: true });
  _deckPaint = next;
  return true;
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
  const caughtUp = prevCount !== null && prevCount > 0 && allItems.length === 0;
  if (caughtUp) {
    const dp = document.getElementById("detailPage");
    if ((dp && dp.classList.contains("open")) || (typeof isYouPageOpen === "function" && isYouPageOpen())
      || (typeof isFleetPageOpen === "function" && isFleetPageOpen())) {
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
    renderEmptyFamilyCard(caughtUp, caughtUp);
    if (typeof syncReplyDock === "function") syncReplyDock();
    return;
  }
  currentFamilyNote = null;
  currentClearBrow = null;
  paintDeck(deck, shown.map(item => {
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
        <div class="notice-top">
          <div class="card-tags">
            ${ownerChipHtml(item.owner)}
            ${providerMarkHtml(item, { showLegacy: false })}
            ${playbookTagHtml(item, { withDot: true })}
            <span class="notice-pill">FYI</span>
            ${renderRevPillHtml(item)}
          </div>
          <span class="age">${relAge(item.created_at)}</span>
        </div>
        <p class="notice-text">${item.subject ? `<strong>${esc(item.subject)}</strong> — ` : ''}${formatInline(item.body, item)}</p>
        <button class="btn-ack" type="button" onclick="event.stopPropagation();captureTap(event);ackCard('${esc(item.code)}')">✓ Got it</button>
        ${cardHintsRowHtml(item, { details: true })}
        ${skillRefFooterHtml(item)}
      </article>`;
    }

    const hintsRow = cardHintsRowHtml(item);
    return `
    <article class="card tappable ${item.urgency === 'urgent' ? 'is-urgent' : ''} ${isNew ? 'is-new-flash' : ''}" id="card-${esc(item.code)}" onclick="onCardTap(event, '${esc(item.code)}')">
      <div class="meta">
        <div class="card-tags">
          ${ownerChipHtml(item.owner)}
          ${providerMarkHtml(item, { showLegacy: false })}
          ${playbookTagHtml(item, { withDot: true })}
          ${item.urgency === "urgent" ? '<span class="badge-urgent">Urgent</span>' : ''}
          ${renderRevPillHtml(item)}
        </div>
        <span class="age">${relAge(item.created_at)}</span>
      </div>
      ${item.subject ? `<h2 class="subject">${esc(item.subject)}</h2>` : ''}
      <p class="body">${formatInline(item.body, item)}</p>
      ${hintsRow || '<div style="height:2px"></div>'}
      ${renderActionControls(item, false)}
      ${skillRefFooterHtml(item)}
    </article>`;
  }).join(""));
  if (typeof syncReplyDock === "function") syncReplyDock();
}

// A card's front hints: its visuals, its project links and a count of the other links. A slim FYI also says
// when it carries Details (its Context, collapsed in Detail). No hints, no row: a bare FYI stays one line tall.
const _HINT_IMG_ICON = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="M21 15l-5-5L5 21"/></svg>`;
const _HINT_VID_ICON = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polygon points="5 3 19 12 5 21 5 3"/></svg>`;
const _HINT_DIAG_ICON = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/><path d="M10 6.5h4.5a3 3 0 0 1 3 3V14"/></svg>`;

function cardHintsRowHtml(item, opts = {}) {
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
  const visualSvg = hasVid ? _HINT_VID_ICON : (hasDiag ? _HINT_DIAG_ICON : _HINT_IMG_ICON);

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
  const detailsPill = opts.details && String(item.context || "").trim() ? '<span class="meta-pill">Details</span>' : '';
  const inner = hintHtml + linkPills + extraPill + detailsPill;
  return inner ? `<div class="hints-row">${inner}</div>` : '';
}

// A finished catch-up rollup linked to a skill-backed catch-up request carries a persisted
// `skill_ref`: one quiet hairline link to that related playbook's Inspector. Every other card renders nothing extra.
const SKILL_REF_OWNER_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/;
const SKILL_REF_SLUG_RE = /^[a-z0-9][a-z0-9._-]{0,63}$/;
const PLAYBOOK_ICON = '<svg class="pb-tag-ic" width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2" y="2" width="12" height="12" rx="2.5"/><path d="M6.5 5.4 10.7 8l-4.2 2.6V5.4Z"/></svg>';

function cardRoutineRef(item) {
  return window.SteerCore.routineRefOf(item);
}

function playbookTagHtml(item, opts) {
  const ref = cardRoutineRef(item);
  if (!ref) return "";
  const dot = opts && opts.withDot ? '<span class="dot" aria-hidden="true">·</span>' : "";
  const live = typeof _routineFromSystem === "function" && Boolean(_routineFromSystem(ref.owner, ref.id));
  const inner = `${PLAYBOOK_ICON}<span class="pb-tag-slug">${esc(ref.id)}</span>`;
  if (live) {
    return `${dot}<button class="pb-tag is-live" type="button" data-pb-owner="${esc(ref.owner)}" data-pb-id="${esc(ref.id)}" title="Inspect playbook ${esc(ref.id)}" onclick="openPlaybookTag(event, this)">${inner}</button>`;
  }
  return `${dot}<span class="pb-tag" data-pb-owner="${esc(ref.owner)}" data-pb-id="${esc(ref.id)}">${inner}</span>`;
}

async function openPlaybookTag(ev, el) {
  if (ev) { ev.stopPropagation(); ev.preventDefault(); }
  const owner = String(el && el.dataset ? el.dataset.pbOwner || "" : "");
  const id = String(el && el.dataset ? el.dataset.pbId || "" : "");
  if (!SKILL_REF_OWNER_RE.test(owner) || !SKILL_REF_SLUG_RE.test(id) || typeof openRoutineInspector !== "function") return;
  if (typeof _routineFromSystem === "function" && !_routineFromSystem(owner, id) && typeof refreshSystemDot === "function") {
    await refreshSystemDot();
  }
  if (typeof _routineFromSystem === "function" && !_routineFromSystem(owner, id)) return;
  openRoutineInspector(owner, id);
}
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
  if (event.target.closest("a, button, textarea, input, .actions, .option-stack, .secondary-bar, .notice-action-row, .alert-action-row, .action-card-controls, .code-copy-btn")) return;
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
  if (!text) return "";
  const lines = text.split(/\r?\n/);
  let out = [], bullets = [], quoteLines = [], inCode = false, codeBuf = [], codeLang = "";
  const flushBullets = () => {
    if (!bullets.length) return;
    out.push(`<ul class="ctx-list">${bullets.join("")}</ul>`);
    bullets = [];
  };
  const flushQuotes = () => {
    if (!quoteLines.length) return;
    const blocks = [];
    let cur = [], qBullets = [];
    const flushQPara = () => {
      if (!cur.length) return;
      blocks.push(`<p class="ctx-quote-p">${cur.map((l) => formatInline(l, item)).join("<br>")}</p>`);
      cur = [];
    };
    const flushQBullets = () => {
      if (!qBullets.length) return;
      blocks.push(`<ul class="ctx-quote-list">${qBullets.join("")}</ul>`);
      qBullets = [];
    };
    for (const qLine of quoteLines) {
      if (!qLine) {
        flushQPara();
        flushQBullets();
      } else if (/^#{1,3}\s+/.test(qLine)) {
        flushQPara();
        flushQBullets();
        blocks.push(`<div class="ctx-quote-h">${formatInline(qLine.replace(/^#{1,3}\s+/, ""), item)}</div>`);
      } else if (/^[•\-*]\s+/.test(qLine)) {
        flushQPara();
        const clean = qLine.replace(/^[•\-*]\s+/, "");
        const kv = !clean.startsWith("**") && clean.match(/^([^:]{2,42}):\s+(.+)$/);
        qBullets.push(kv
          ? `<li class="ctx-quote-item"><strong class="ctx-quote-lead">${esc(kv[1])}:</strong> ${formatInline(kv[2], item)}</li>`
          : `<li class="ctx-quote-item">${formatInline(clean, item)}</li>`);
      } else {
        flushQBullets();
        cur.push(qLine);
      }
    }
    flushQPara();
    flushQBullets();
    if (blocks.length) {
      out.push(`<blockquote class="ctx-quote">${blocks.join("")}</blockquote>`);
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
  // No context, no box (HS825): an empty "Context" card is only a line to scroll past.
  if (!text) return "";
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
