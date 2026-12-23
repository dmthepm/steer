function _stripWirePrefix(raw) {
  return window.SteerCore.stripWirePrefix(raw);
}

function _formatReplyReceipt(item) {
  if (item && item.reply_receipt && typeof item.reply_receipt === "object" && typeof item.reply_receipt.actor_label === "string") {
    return item.reply_receipt;
  }
  return window.SteerCore.formatReplyReceipt(item);
}

/* ---- Thread: one calm meta line per turn ----
 * Agent card:  <Team> [12px mono provider mark] · <Decision, on the root card with options> · <time>
 * Your reply:  You · [12px mono intent shape] <Intent word> · <time>, as its own row under the card it answered.
 * One glyph per line, always just after the author, so the shapes form one scan column. Only state earns a pill
 * (Active, Folded); the reply row itself says a card was answered. */
function _threadTime(ts) {
  const d = ts ? new Date(ts) : null;
  if (!d || Number.isNaN(d.getTime())) return "";
  const sameDay = d.toDateString() === new Date().toDateString();
  return d.toLocaleString(undefined, sameDay ? { hour: "numeric", minute: "2-digit" } : { month: "short", day: "numeric" });
}

/** who + mark, then " · " + [shape] word, then " · " + time. The mark and shape are fixed SteerCore markup. */
function _threadMetaHtml({ who, mark = "", glyph = "", word = "", ts = "" }) {
  const time = _threadTime(ts);
  const sep = '<span class="thread-sep" aria-hidden="true">·</span>';
  return `<span class="thread-author"><span class="thread-who">${esc(who)}</span>${mark}`
    + (word ? `${sep}<span class="thread-intent">${glyph}${esc(word)}</span>` : "")
    + (time ? `${sep}<time class="thread-time">${esc(time)}</time>` : "") + "</span>";
}

/* Newest turn first (SteerCore.threadTimeline): the 2 newest show, older ones fold behind "Show N earlier".
 * A turn is one card, with your reply to it right under it. The open card wears Active and never folds away.
 * threadEarlierCode is the open card whose earlier turns are showing: kept across re-renders of that card,
 * cleared when Detail opens another card or reopens after a close. */
let threadEarlierCode = null;

function renderThreadTurnsHtml(thread, code, owner) {
  const core = window.SteerCore;
  const codes = new Set(thread.map(e => e.code));
  const rootCode = (thread.find(e => e.kind !== "dump" && !(e.parent_code && codes.has(e.parent_code))) || {}).code;
  const turnMeta = (e, o) => core.threadTurnMeta(e, o);
  const tl = core.threadTimeline(thread, code, threadEarlierCode === code);
  const turnHtml = ({ entry, current: isCurrent }, earlier) => {
    const hid = earlier && !tl.expanded ? " hidden" : "";
    const isFolded = entry.state === "folded";
    const isDump = entry.kind === "dump";
    const foldDest = (isFolded && entry.folded_into && CARD_CODE_RE.test(String(entry.folded_into).toUpperCase()))
      ? String(entry.folded_into).toUpperCase() : "";
    const pillHtml = isCurrent
      ? `<span class="thread-pill is-active">Active</span>`
      : (isFolded ? `<span class="thread-pill is-folded">Folded</span>` : "");
    const agent = isDump ? { word: "" } : turnMeta(entry, { isRoot: entry.code === rootCode });
    const title = entry.subject && entry.subject !== DUMP_SUBJECT_SENTINEL ? entry.subject : (isDump ? "Thought dump" : "Card");
    const agentMeta = _threadMetaHtml({
      who: isDump ? OWNER_NAME : ownerName(owner), mark: isDump ? "" : providerMarkHtml(entry), word: agent.word, ts: entry.created_at,
    });
    const rows = [`
        <li${earlier ? ` class="thread-earlier"${hid}` : ""} data-thread-code="${esc(entry.code)}" data-thread-owner="${esc(owner || "")}"><button class="thread-entry${isFolded ? " is-folded" : ""}" type="button" ${isCurrent ? 'aria-current="true"' : ""}
            onclick="openArchivedCard(this.parentNode.dataset.threadCode, null, this.parentNode.dataset.threadOwner)">
          <span class="thread-code">${entry.code}</span>
          <span class="thread-subject">
            ${agentMeta}
            <span class="thread-title">${esc(title)}</span>
            ${foldDest ? `<span class="thread-sub">Folded into ${esc(foldDest)}</span>` : ""}
          </span>
          ${pillHtml}
        </button></li>`];
    const reply = !isDump && entry.state === "answered" && entry.reply ? (_stripWirePrefix(entry.reply) || entry.reply) : "";
    if (reply) {
      const you = turnMeta(entry, { operator: true });
      rows.push(`
        <li class="thread-you${earlier ? " thread-earlier" : ""}"${hid}><div class="thread-entry is-you">
          <span class="thread-code" aria-hidden="true"></span>
          <span class="thread-subject">
            ${_threadMetaHtml({ who: "You", glyph: you.icon ? intentIconHtml(you.icon) : "", word: you.word || "Steer", ts: entry.resolved_at })}
            <span class="thread-title">${esc(reply)}</span>
          </span>
        </div></li>`);
    }
    return rows.join("");
  };
  const toggleHtml = tl.toggle ? `
        <li class="thread-more"><button class="thread-more-btn" type="button" aria-expanded="${tl.expanded}"
            data-hidden-count="${tl.hiddenCount}" onclick="toggleThreadEarlier(this)">${esc(tl.toggle.label)}</button></li>` : "";
  return tl.recent.map(t => turnHtml(t, false)).join("")
    + toggleHtml + tl.earlier.map(t => turnHtml(t, true)).join("");
}

/** One tap shows or folds the turns below the toggle in place; the open card remembers it across re-renders. */
function toggleThreadEarlier(btn) {
  const open = btn.getAttribute("aria-expanded") !== "true";
  threadEarlierCode = open ? activeDetailCode : null;
  btn.closest("ol").querySelectorAll(".thread-earlier").forEach(li => { li.hidden = !open; });
  btn.setAttribute("aria-expanded", String(open));
  btn.textContent = window.SteerCore.threadToggleLabel(Number(btn.dataset.hiddenCount) || 0, open);
}

/* ---- Full-Page Slide-In Detail View (supports open, snoozed, and durable read-only closed receipts) ---- */
function openDetail(code, fetchedItem = null, opts = null) {
  viewEpoch++;
  userChangedView = true;
  hideLiveBanner();
  _hideSystemPage(true, true);
  clearShownNotification(code);
  const item = fetchedItem
    || allItems.find(i => i.code === code)
    || (typeof parkedActionItems !== "undefined" && Array.isArray(parkedActionItems) ? parkedActionItems.find(i => i.code === code) : null)
    || snoozedItems.find(i => i.code === code);
  if (!item) { _syncBodyOverflow(); return; }
  const isClosed = item.status && item.status !== "open";
  const isSnoozed = item.status === "open" && item.snoozed_until && Date.parse(item.snoozed_until) > Date.now();
  const isParkedAction = !isClosed && item.kind === "action" && Boolean(
    item.parked || (typeof parkedActionItems !== "undefined" && Array.isArray(parkedActionItems) && parkedActionItems.some(i => i.code === code))
  );
  // Re-rendering the sheet drops any dock inside it: close it first so its draft is kept (one dock per screen).
  if (code !== activeDetailCode) threadEarlierCode = null; // another card, or a reopen: its Thread starts folded
  if (typeof closeReplyDock === "function") closeReplyDock({ restoreFocus: false });
  activeDetailCode = code;
  activeDetailItem = item;
  const page = document.getElementById("detailPage");
  page.classList.remove("dragging");
  page.style.transform = "";
  const created = new Date(item.created_at).toLocaleString(undefined, {
    month: "short", day: "numeric", hour: "numeric", minute: "2-digit"
  });
  const ageHours = Math.max(0, (Date.now() - Date.parse(item.created_at)) / 3600000);
  const isStaleAge = !isClosed && ageHours >= 48;
  const isAction = typeof isActionItem === "function" && isActionItem(item);
  const actionHint = isAction && item.action_meta && typeof item.action_meta.hint === "string"
    ? item.action_meta.hint.trim() : "";
  const ageBannerHtml = `<div class="detail-age-row ${isStaleAge ? 'is-stale' : ''}">${isStaleAge ? '<span class="stale-dot"></span>' : ''}<span>${esc(relAge(item.created_at))} · ${esc(created)}</span>${actionHint ? `<span class="action-hint-pill">${esc(actionHint)}</span>` : ""}</div>`;
  const resolvedWhen = item.resolved_at ? new Date(item.resolved_at).toLocaleString(undefined, {
    month: "short", day: "numeric", hour: "numeric", minute: "2-digit"
  }) : "";
  const isDump = item.kind === "dump";
  const foldedIntoCode = (item.folded_into && CARD_CODE_RE.test(String(item.folded_into).toUpperCase()))
    ? String(item.folded_into).toUpperCase() : "";
  const replyReceipt = (isClosed && !isDump && !foldedIntoCode) ? _formatReplyReceipt(item) : null;
  const replyText = replyReceipt ? (replyReceipt.clean_text || "") : "";
  const humanRole = id => (window.SteerCore && typeof window.SteerCore.humanRoleLabel === "function" ? window.SteerCore.humanRoleLabel(id) : id);
  const dumpTarget = item.target_agent ? humanRole(item.target_agent) : ownerName(item.owner);
  const closedBannerHtml = isDump ? renderReceiptCard({
      actor: "You sent",
      meta: `${item.status === "delivered" ? `✓ Delivered to ${dumpTarget}` : `Queued for ${dumpTarget}`}${resolvedWhen ? ` · ${resolvedWhen}` : ""}`,
    }) : (isClosed && foldedIntoCode ? `
    <div class="closed-banner">
      <div class="closed-banner-top">Folded into ${esc(foldedIntoCode)}${resolvedWhen ? ` · ${esc(resolvedWhen)}` : ''}</div>
      <div>${esc(item.reply_text || `Folded into ${foldedIntoCode}`)}</div>
    </div>` : (isClosed && replyReceipt ? renderReceiptCard({
      actor: replyReceipt.actor_label,
      meta: `${replyReceipt.delivery_label}${resolvedWhen ? ` · ${resolvedWhen}` : ""}`,
      text: replyText,
      extraHtml: (item.reply_links || []).length ? `<div class="reply-links">${linkChipsHtml(item.reply_links)}</div>` : "",
    }) : (isClosed ? `
    <div class="closed-banner">
      <div class="closed-banner-top">✓ ${esc(item.status)}${resolvedWhen ? ` · ${esc(resolvedWhen)}` : ''}</div>
      <div>Closed</div>
      ${(item.reply_links || []).length ? `<div class="reply-links">${linkChipsHtml(item.reply_links)}</div>` : ""}
    </div>` : (isSnoozed ? `
    <div class="closed-banner">
      <div class="closed-banner-top">Snoozed · wakes ${esc(formatWakeTime(item.snoozed_until))}</div>
      <div>Still open — tap Wake or decide below whenever you're ready.</div>
    </div>` : (isParkedAction ? `
    <div class="action-parked-banner">
      <div class="action-parked-banner-top">Saved in My Actions</div>
      <div>Parked out of the swipe deck — finish anytime or move back to deck below.</div>
    </div>` : "")))));
  const ackObj = (item.waiting_ack && typeof item.waiting_ack === "object") ? item.waiting_ack : null;
  const ackProofTxt = (ackObj && typeof ackObj.proof === "string") ? ackObj.proof.trim() : "";
  const ackStatusTxt = [(ackObj && typeof ackObj.status === "string") ? ackObj.status.trim() : "", ackProofTxt].filter(Boolean).join(": ");
  const ackWhen = (ackStatusTxt && ackObj.at) ? relAge(ackObj.at) : "";
  const ackSender = (ackStatusTxt && typeof ackObj.sender === "string") ? ackObj.sender.trim() : "";
  const ackMetaParts = ["Agent update"];
  if (ackSender) ackMetaParts.push(/^[a-z0-9]+(?:[-_][a-z0-9]+)+$/.test(ackSender) ? humanRole(ackSender) : ackSender);
  if (ackWhen) ackMetaParts.push(ackWhen);
  const ackHistory = (ackObj && Array.isArray(ackObj.history))
    ? ackObj.history.filter(h => h && typeof h.status === "string" && h.status.trim())
    : [];
  const earlierAcks = ackHistory.length > 1 ? ackHistory.slice(0, -1).reverse() : [];
  const earlierAcksHtml = earlierAcks.length ? `
      <details class="agent-update-history">
        <summary>+${earlierAcks.length} earlier ${earlierAcks.length === 1 ? "update" : "updates"}</summary>
        <div class="agent-update-history-list">
          ${earlierAcks.map(h => {
            const hWhen = h.at ? relAge(h.at) : "";
            const hWho = (typeof h.sender === "string" && h.sender.trim()) ? h.sender.trim() : "";
            const hMeta = [hWho, hWhen].filter(Boolean).join(" · ");
            const mark = providerMarkHtml(h);
            return `<div class="agent-update-history-item">
              ${hMeta || mark ? `<div class="agent-update-history-meta">${esc(hMeta)}${mark}</div>` : ""}
              <div class="agent-update-history-text">${esc(h.status.trim())}</div>
            </div>`;
          }).join("")}
        </div>
      </details>` : "";
  const agentUpdateBannerHtml = ackStatusTxt ? `
    <div class="agent-update-banner" id="detailAgentUpdate">
      <div class="agent-update-top"><span class="agent-update-dot" aria-hidden="true"></span><span>${esc(ackMetaParts.join(" · "))}</span>${providerMarkHtml(ackObj)}</div>
      <div class="agent-update-body">${esc(ackStatusTxt)}</div>
      ${earlierAcksHtml}
    </div>` : "";
  const mediaItems = item.media_items || [];
  const mc = mediaItems.length;
  const imgUrls = mediaItems.filter(m => m.type === "image").map(m => m.url);
  const diagUrls = mediaItems.filter(m => m.type === "diagram").map(m => m.url);
  mediaItems.forEach(m => { if (m.type === "image" && m.svg) svgMediaUrls.add(m.url); });
  let imgSeq = 0;
  let diagSeq = 0;
  const galleryHtml = mc > 0 ? `
    <div class="gallery-wrap">
      <div class="gallery${mc > 1 ? ' multi' : ''}">
        ${mediaItems.map((m, idx) => {
          if (m.type === "video") {
            return `<div class="gallery-slide">
              ${mc > 1 ? `<span class="gallery-count">${idx + 1} / ${mc}</span>` : ''}
              <video class="card-video" src="${esc(m.url)}" controls playsinline preload="metadata"></video>
            </div>`;
          }
          if (m.type === "diagram") {
            const dIdx = diagSeq++;
            return `<div class="gallery-slide">
              ${mc > 1 ? `<span class="gallery-count">${idx + 1} / ${mc}</span>` : ''}
              <div class="diagram-frame-wrap">
                <iframe class="card-diagram" sandbox="" src="${esc(m.url)}" title="Editorial visual ${idx + 1}"></iframe>
                <button class="diagram-tap-overlay" type="button" aria-label="Open visual ${idx + 1} in full view" onclick='openLightboxDiagram(${JSON.stringify(diagUrls)}, ${dIdx})'></button>
              </div>
            </div>`;
          }
          const lbIdx = imgSeq++;
          return `<div class="gallery-slide" data-img="loading">
            ${mc > 1 ? `<span class="gallery-count">${idx + 1} / ${mc}</span>` : ''}
            <img class="card-img${m.svg ? ' is-svg' : ''}" ${typeof cardMediaSrcAttr === "function" ? cardMediaSrcAttr(m.url, m.svg) : `src="${esc(m.url)}"`} alt="Visual ${idx + 1}" loading="eager" decoding="sync" onclick='openLightboxUrls(${JSON.stringify(imgUrls)}, ${lbIdx})' />
          </div>`;
        }).join("")}
      </div>
    </div>` : "";

  const allLinks = item.links || [];
  const isProj = lk => lk.kind === "project" || /linear\.app\/[^/]+\/project\//i.test(lk.url || "");
  const projLinks = allLinks.filter(isProj);
  const childLinks = allLinks.filter(lk => !isProj(lk));
  const renderChip = (lk, isP) => {
    if (!safeHttpUrl(lk && lk.url)) return "";
    const lbl = formatLinkLabel(lk, isP);
    return `<a class="link-chip ${isP ? 'is-project' : ''}" href="${esc(lk.url)}" title="${esc(lbl)}" target="_blank" rel="noopener noreferrer">${linkIcon(lk)}<span class="link-lbl">${esc(lbl)}</span></a>`;
  };
  const visibleChildren = childLinks.slice(0, 2);
  const extraChildren = childLinks.slice(2);
  const linksHtml = allLinks.length ? `
    <div class="sheet-links-group">
      ${projLinks.length ? `<div class="sheet-links">${projLinks.map(lk => renderChip(lk, true)).join("")}</div>` : ''}
      ${childLinks.length ? `<div class="sheet-links ${projLinks.length ? 'child-issues' : ''}">
        ${visibleChildren.map(lk => renderChip(lk, false)).join("")}
        ${extraChildren.length ? `<div class="child-links-extra" id="detailExtraLinks">${extraChildren.map(lk => renderChip(lk, false)).join("")}</div>
          <button class="links-more-btn" type="button" onclick="toggleDetailLinks(this, ${extraChildren.length})">+${extraChildren.length} more ${extraChildren.length === 1 ? 'link' : 'links'} ▾</button>` : ''}
      </div>` : ''}
    </div>` : "";

  // Right column: the quiet cross-card `>_` (business cards only), then Snooze / Wake. A closed card adds
  // nothing here: the page's first block already states how it closed, and when (HS588).
  // Snooze drops its word to the clock alone when a long title squeezes the column (container query).
  const navSys = typeof navSystemButtonHtml === "function" ? navSystemButtonHtml(item) : "";
  const rightNavHtml = `<div class="nav-right">${navSys}${isClosed
    ? ""
    : (isSnoozed
        ? `<button class="nav-snooze" type="button" data-code="${esc(item.code)}" onclick="unsnoozeCard(this.dataset.code);closeDetail()">Wake</button>`
        : `<button class="nav-snooze" type="button" aria-label="Snooze" data-code="${esc(item.code)}" onclick="openSnooze(this.dataset.code)">${CLOCK_ICON}<span class="snooze-lbl"> Snooze</span></button>`)}</div>`;
  const thread = Array.isArray(item.thread) ? item.thread.filter(entry => CARD_CODE_RE.test(entry.code)) : [];
  const revisionsHtml = isAlertItem(item) ? "" : renderDetailRevisionsHtml(item);
  const threadHtml = thread.length > 1 ? `
    <section class="detail-thread" aria-labelledby="threadTitle">
      <h2 id="threadTitle">Thread</h2>
      <ol>${renderThreadTurnsHtml(thread, code, item.owner)}</ol>
    </section>` : "";
  // A closed card's Follow-up raises the same reply dock (parent_code = this card), never an inline box.
  const followUpHtml = isClosed && Object.hasOwn(OWNER_LABELS, item.owner) ? `
    <div class="detail-follow-up">
      <button class="btn-steer-full" type="button" data-reply-code="${esc(item.code)}" data-reply-mode="followup" aria-expanded="false">Follow-up</button>
    </div>` : "";
  const actionsSectionHtml = isClosed ? "" : `
        <div class="detail-actions" id="detailActions">
          ${renderActionControls(item, true)}
        </div>`;

  // The note goes to both legs, so name both recipients before typing (local tools alone for its own cards).
  const fixResendTo = item.owner === LOCAL_OWNER && item.target_agent === TOOLS_ROLE
    ? "Tools" : `${ownerName(item.owner)} + Tools`;
  const fixResendShort = fixResendTo === "Tools" ? "Tools" : ownerName(item.owner);
  // One verb ("Flag a problem"), one recipient on the send button; an FYI has nothing to fix, so no flag.
  const isFyi = item.kind === "notice" && !isAlertItem(item);
  const fixResendHtml = isDump || isFyi ? "" : `
        <div class="fix-resend" id="fixResend">
          <button class="btn-fix-resend" id="fixResendBtn" type="button" aria-expanded="false" aria-controls="fixResendConfirm">
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><polyline points="1 4 1 10 7 10"/><path d="M3.5 15a9 9 0 1 0 2.1-9.4L1 10"/></svg>
            Flag a problem
          </button>
          <form class="fix-resend-confirm" id="fixResendConfirm" hidden>
            <input id="fixResendNote" type="text" maxlength="500" autocomplete="off" enterkeyhint="send" placeholder="What went wrong?" aria-label="What went wrong (optional), sent to ${esc(fixResendTo)}" />
            <button class="btn-fix-send" id="fixResendSend" type="submit" aria-label="Send to ${esc(fixResendTo)}">Send to ${esc(fixResendShort)}</button>
          </form>
        </div>`;
  const isAlert = isAlertItem(item);
  const alertMeta = isAlert ? item.alert_meta : null;
  const alertSev = isAlert ? alertSeverityInfo(alertMeta) : null;
  const alertOwnerSt = isAlert ? alertOwnerStatus(alertMeta, item) : null;
  const alertDetailHtml = isAlert ? (() => {
    const metrics = alertMetricsParts(alertMeta, true);
    const metricsHtml = metrics.length ? `<span class="alert-metrics">${esc(metrics.join(" · "))}</span>` : "";
    const sentryChip = alertSentryChipHtml(item, alertMeta, false);
    const extraLinks = (item.links || []).filter(lk => lk && safeHttpUrl(lk.url) && !/sentry\.io/i.test(String(lk.url)));
    const extraLinksHtml = extraLinks.length ? `<div class="sheet-links">${extraLinks.map(lk => renderChip(lk, isProj(lk))).join("")}</div>` : "";
    return `
      <div class="alert-detail-summary is-sev-${alertSev.key}">
        ${(metricsHtml || sentryChip) ? `<div class="alert-metrics-row" style="margin:0">${metricsHtml}${sentryChip}</div>` : ""}
        <div class="alert-owner-row" style="margin:0">
          <span class="alert-owner-pill ${alertOwnerSt.cls}"><span class="alert-owner-dot" aria-hidden="true"></span>${esc(alertOwnerSt.who)} · ${esc(alertOwnerSt.state)}</span>
        </div>
        ${alertSev.key !== "resolved" && isSentryAlert(alertMeta) && canAskAlertCloseout(item) ? `<div class="alert-closeout-bar" style="margin-top:4px"><button class="btn-alert-closeout" type="button" data-code="${esc(item.code)}" data-owner="${esc(item.owner || "")}" onclick="requestSentryCloseout(this.dataset.code, this, this.dataset.owner)">Ask agent to close in Sentry</button></div>` : ""}
      </div>
      ${renderAlertBreakdownHtml(item, alertMeta, true)}
      ${extraLinksHtml}
      ${renderAlertTimelineHtml(alertMeta)}`;
  })() : "";
  // A body that only repeats the title (an in-flight request) says nothing new: the heading already shows it.
  const _norm = t => String(t || "").replace(/\s+/g, " ").trim().toLowerCase();
  const bodyRepeatsTitle = Boolean(item.subject) && _norm(item.body) === _norm(item.subject);
  const bodyBlock = (isAlert || isAction || bodyRepeatsTitle) ? { html: "", folded: false } : renderBodyBlockHtml(item.body, item);
  const actionDetailHtml = isAction && typeof renderActionBodyHtml === "function"
    ? renderActionBodyHtml(item, true) : "";
  // Risk Strip: a canonical ## Risk block becomes 4 cells under the title, and leaves Context so it never shows twice.
  const risk = window.SteerCore.parseRiskStrip(item.context);
  const riskHtml = !risk ? "" : `<dl class="risk-strip" aria-label="Risk">${risk.axes.map(a =>
    `<div class="risk-cell is-${a.level}"><dt>${esc(a.label)}</dt><dd>${esc(a.value)}</dd></div>`).join("")}</dl>`;
  const ctxText = risk ? risk.restContext : item.context;
  // No context, no box: an empty "Context" card only adds a line to scroll past.
  const hasCtx = Boolean(ctxText && String(ctxText).trim());
  const detailCtxHtml = !hasCtx ? "" : renderContextBlockHtml(ctxText, item, isAlert ? false : (isFyi || bodyBlock.folded));
  const navBadgesHtml = isAlert
    ? alertTagHtml(alertSev)
    : (isAction
        ? `<span class="action-kind-pill">Action</span>${renderRevPillHtml(item)}`
        : `${item.urgency === "urgent" ? '<span class="badge-urgent">Urgent</span>' : ''}${renderRevPillHtml(item)}`);
  // D441: an unconfirmed open shows no queued action and offers no Discard (state.js).
  const conflictRow = !steerOpenConfirmed ? null : (opts && opts.offlineConflict)
    || (typeof offlineOutboxCache !== "undefined" && Array.isArray(offlineOutboxCache)
      ? offlineOutboxCache.find(r => r && (typeof dumpInSession !== "function" || dumpInSession(r)) && (r.status === "conflict" || r.status === "failed") && String(r.card_code || "").toUpperCase() === String(code || "").toUpperCase())
      : null);
  const conflictBannerHtml = conflictRow ? `
    <div class="detail-offline-conflict" id="detailOfflineConflict">
      <div class="detail-offline-conflict-top">Offline action needs review</div>
      <div class="detail-offline-conflict-body">${esc(conflictRow.label || "Queued action")} · ${esc(conflictRow.conflict_message || "Needs review")}</div>
      <div class="detail-offline-conflict-actions">
        <button class="offline-conflict-btn" type="button" id="detailDiscardConflictBtn">Discard offline action</button>
      </div>
    </div>` : "";
  const madeByHtml = providerMarkHtml(item, { showLegacy: false }) + (typeof playbookTagHtml === "function" ? playbookTagHtml(item) : "");
  // D511: the old card's visuals stop watching (and retrying) before its markup is replaced.
  if (typeof releaseImageWatches === "function") releaseImageWatches(page);
  page.innerHTML = `
    <div class="detail-nav">
      <button class="nav-back" type="button" onclick="closeDetail()">
        <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><polyline points="15 18 9 12 15 6"/></svg>
        Back
      </button>
      <div class="nav-title">
        ${ownerChipHtml(item.owner, "nav-owner")}
        ${navBadgesHtml}
      </div>
      ${rightNavHtml}
    </div>
    <div class="detail-scroll" id="detailScroll">
      <div class="detail-inner">
        ${conflictBannerHtml}
        ${closedBannerHtml}
        ${agentUpdateBannerHtml}
        ${ageBannerHtml}
        ${madeByHtml ? `<div class="detail-pb-row">${madeByHtml}</div>` : ""}
        ${isDump ? `<h1 class="subject" style="font-size:19px;margin-bottom:8px">${esc(item.subject && item.subject !== DUMP_SUBJECT_SENTINEL ? item.subject : "Thought dump")}</h1>` : (item.subject ? `<h1 class="subject" style="font-size:19px;margin-bottom:8px">${esc(item.subject)}</h1>` : '')}
        ${riskHtml}
        ${isAlert ? alertDetailHtml : (isAction ? `${actionDetailHtml}${linksHtml}` : `${bodyBlock.html}${linksHtml}`)}
        ${galleryHtml}
        ${detailCtxHtml}
        ${actionsSectionHtml}
        ${revisionsHtml}
        ${threadHtml}
        ${skillRefFooterHtml(item)}
        <button class="detail-hide-waiting" id="detailHideWaiting" type="button" ${canHideWaiting(code) ? '' : 'hidden'} data-code="${esc(code)}" onclick="dismissWaiting(this, this.dataset.code)">Hide from Working</button>
        ${fixResendHtml}
        <div class="ctx-meta-line">${esc(item.target_agent ? humanRole(item.target_agent) : ownerName(item.owner))} · ${esc(item.code)} · ${esc(created)}</div>
        ${followUpHtml}
      </div>
    </div>`;

  if (conflictRow) {
    const dBtn = document.getElementById("detailDiscardConflictBtn");
    if (dBtn && typeof discardOfflineConflict === "function") {
      dBtn.onclick = async () => {
        await discardOfflineConflict(conflictRow.id);
        const box = document.getElementById("detailOfflineConflict");
        if (box) box.remove();
        if (typeof toast === "function") toast("Offline action discarded");
      };
    }
  }
  if (fixResendHtml) bindFixResend(item);
  dedupeDetailLinks(page);
  page.setAttribute("aria-hidden", "false");
  page.classList.add("open");
  _ensureDetailImagesPainted(page);
  _syncBodyOverflow();
}

function _ensureDetailImagesPainted(page) {
  if (!page || typeof page.querySelectorAll !== "function") return;
  const imgs = page.querySelectorAll(".card-img");
  if (!imgs || !imgs.length) return;
  for (const img of imgs) {
    // D511: a skeleton while it loads, quiet retries if the server blinks, then "Tap to retry".
    if (typeof watchImageLoad === "function") watchImageLoad(img, img.parentElement);
    if (img.getAttribute?.("data-media-src") && typeof hydrateCardMediaImage === "function") hydrateCardMediaImage(img);
    const repaint = () => {
      if (!img || !img.style) return;
      img.style.transform = "translateZ(0)";
      if (typeof requestAnimationFrame === "function") {
        requestAnimationFrame(() => { img.style.transform = ""; });
      } else {
        img.style.transform = "";
      }
    };
    if (img.complete && img.naturalWidth > 0) {
      repaint();
    } else if (typeof img.addEventListener === "function") {
      img.addEventListener("load", repaint, { once: true });
      if (typeof img.decode === "function") img.decode().then(repaint, () => {});
    }
    setTimeout(repaint, 300);
  }
}

function closeDetail() {
  viewEpoch++;
  userChangedView = true;
  _hideDetailPage();
  _syncBodyOverflow();
  refreshHistoryShown();
  if (typeof _pendingFocusBalanceQuote !== "undefined" && _pendingFocusBalanceQuote) {
    _pendingFocusBalanceQuote = false;
    if (allItems.length === 0 && typeof collapseHomeDrawersAndFocusQuote === "function") {
      collapseHomeDrawersAndFocusQuote();
    }
  }
}

// Native iOS left-edge swipe right to go back (shared by Detail view and System view).
// Uses non-passive touchstart/touchmove so iOS WebKit's native left-edge history back-swipe
// cannot hijack the gesture, reveal a cached prior page, or cancel before closeSystemPage() runs.
function bindEdgeSwipeBack(page, onClose) {
  if (!page) return;
  let startX = 0, startY = 0, dx = 0, tracking = false, dragging = false;
  const resetDrag = () => {
    tracking = false;
    dragging = false;
    dx = 0;
    if (page.classList) page.classList.remove("dragging");
    if (page.style) {
      page.style.transform = "";
      page.style.transition = "";
    }
  };
  page._edgeSwipeReset = resetDrag;
  page.addEventListener("touchstart", e => {
    if (!page.classList.contains("open") || !e.touches || e.touches.length !== 1) return;
    const t = e.touches[0];
    if (t.clientX > 38) return;
    const target = e.target;
    const onControl = !!(target && target.closest && target.closest("button, a, input, textarea, select, label"));
    if (onControl) return;
    if (t.clientX <= 26 && e.cancelable && typeof e.preventDefault === "function") {
      e.preventDefault();
    }
    startX = t.clientX;
    startY = t.clientY;
    dx = 0;
    dragging = false;
    tracking = true;
  }, {passive: false});
  page.addEventListener("touchmove", e => {
    if (!tracking || !e.touches || !e.touches.length) return;
    const t = e.touches[0];
    const deltaX = t.clientX - startX;
    const deltaY = Math.abs(t.clientY - startY);
    if (!dragging && deltaY > Math.max(8, deltaX)) { tracking = false; return; }
    if (deltaX <= 0) return;
    if (!dragging && deltaX <= 6) return;
    dragging = true;
    dx = deltaX;
    if (e.cancelable && typeof e.preventDefault === "function") e.preventDefault();
    page.classList.add("dragging");
    page.style.transform = `translateX(${dx}px)`;
  }, {passive: false});
  page.addEventListener("touchend", () => {
    if (!tracking) return;
    const shouldClose = dx > 85;
    resetDrag();
    if (shouldClose) onClose();
  }, {passive: true});
  page.addEventListener("touchcancel", () => {
    if (tracking || dragging || (page.classList && page.classList.contains("dragging")) || (page.style && page.style.transform)) {
      resetDrag();
    }
  }, {passive: true});
  const resetOnLifecycle = () => {
    if (tracking || dragging || (page.classList && page.classList.contains("dragging")) || (page.style && (page.style.transform || page.style.transition))) {
      resetDrag();
    }
  };
  if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
    window.addEventListener("pageshow", resetOnLifecycle);
    window.addEventListener("blur", resetOnLifecycle);
  }
  if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
    document.addEventListener("visibilitychange", resetOnLifecycle);
  }
}

// One URL, one chip per page: a link chip whose URL already appeared above (inline in the body, a breakdown
// row, an earlier chip) is dropped; prose links stay. Empty chip rows go, and "+N more" recounts.
function _linkKey(href) {
  try {
    const u = new URL(href, location.href);
    return `${u.protocol}//${u.host.toLowerCase()}${u.pathname.replace(/\/+$/, "")}${u.search}`;
  } catch (_) { return String(href || ""); }
}
function dedupeDetailLinks(page) {
  const scroll = page && page.querySelector ? page.querySelector("#detailScroll") : null;
  if (!scroll) return;
  const seen = new Set();
  for (const a of scroll.querySelectorAll("a[href]")) {
    const key = _linkKey(a.getAttribute("href"));
    if (!key) continue;
    if (seen.has(key) && a.classList.contains("link-chip")) a.remove();
    else seen.add(key);
  }
  const extra = scroll.querySelector("#detailExtraLinks");
  const more = extra ? extra.parentElement.querySelector(".links-more-btn") : null;
  if (extra && more) {
    const n = extra.querySelectorAll(".link-chip").length;
    if (!n) { extra.remove(); more.remove(); }
    else {
      more.textContent = `+${n} more ${n === 1 ? "link" : "links"} ▾`;
      more.setAttribute("onclick", `toggleDetailLinks(this, ${n})`);
    }
  }
  for (const row of scroll.querySelectorAll(".sheet-links, .alert-breakdown-links")) {
    if (!row.querySelector("a, button")) row.remove();
  }
  for (const group of scroll.querySelectorAll(".sheet-links-group")) {
    if (!group.querySelector("a")) group.remove();
  }
}

function toggleDetailLinks(btn, extraCount) {
  const box = document.getElementById("detailExtraLinks");
  if (!box) return;
  const open = box.classList.toggle("open");
  btn.textContent = open
    ? "Show fewer ▴"
    : `+${extraCount} more ${extraCount === 1 ? 'link' : 'links'} ▾`;
}

/* ---- Snooze Picker ---- */
function computeSnoozePreviews() {
  const now = new Date();
  const plus1h = new Date(now.getTime() + 1 * 3600 * 1000);
  const tonightCand = new Date(now);
  tonightCand.setHours(19, 0, 0, 0);
  const tonight = tonightCand.getTime() > now.getTime() + 30 * 60 * 1000
    ? tonightCand
    : new Date(now.getTime() + 3 * 3600 * 1000);
  const tom = new Date(now); tom.setDate(tom.getDate() + 1); tom.setHours(8, 0, 0, 0);
  const daysToMon = (8 - now.getDay()) % 7 || 7;
  const nextWk = new Date(now); nextWk.setDate(nextWk.getDate() + daysToMon); nextWk.setHours(8, 0, 0, 0);
  const fmt = d => d.toLocaleString(undefined, { weekday: "short", hour: "numeric", minute: "2-digit" });
  return [
    { key: "1h", label: "In 1 hour", sub: fmt(plus1h) },
    { key: "tonight", label: "Tonight", sub: fmt(tonight) },
    { key: "tomorrow", label: "Tomorrow morning", sub: fmt(tom) },
    { key: "next_week", label: "Next week", sub: fmt(nextWk) },
  ];
}

function openSnooze(code) {
  if (steerReadOnly()) return;
  snoozeTargetCode = code;
  const grid = document.getElementById("snoozeGrid");
  grid.innerHTML = computeSnoozePreviews().map(p => `
    <button class="snooze-opt" type="button" data-snooze-key="${esc(p.key)}" data-snooze-label="${esc(p.label)}" onclick="confirmSnooze(event, this.dataset.snoozeKey, this.dataset.snoozeLabel)">
      <span>${esc(p.label)}</span>
      <span class="snooze-sub">${esc(p.sub)}</span>
    </button>`).join("");
  const backdrop = document.getElementById("snoozeBackdrop");
  backdrop.classList.add("open");
  backdrop.setAttribute("aria-hidden", "false");
  if (typeof _syncBodyOverflow === "function") _syncBodyOverflow();
  // A real dialog: focus lands on the first option and returns to the Snooze button on close.
  if (typeof openDialogFocus === "function") openDialogFocus(document.getElementById("snoozeDialog") || backdrop, grid.querySelector(".snooze-opt"));
}

function closeSnooze({ restoreFocus = true } = {}) {
  snoozeTargetCode = null;
  const backdrop = document.getElementById("snoozeBackdrop");
  const wasOpen = backdrop.classList.contains("open");
  backdrop.classList.remove("open");
  backdrop.setAttribute("aria-hidden", "true");
  if (typeof _syncBodyOverflow === "function") _syncBodyOverflow();
  const sheet = document.getElementById("snoozeDialog") || backdrop;
  if (wasOpen && restoreFocus && typeof restoreDialogFocus === "function") restoreDialogFocus(sheet);
  else if (sheet) sheet._returnFocus = null;
}

async function confirmSnooze(ev, preset, label) {
  if (steerReadOnly()) return;
  const code = snoozeTargetCode;
  captureTap(ev);
  closeSnooze({ restoreFocus: false });
  closeDetail();
  if (!code) return;
  const savedItem = allItems.find(i => i.code === code) || null;
  triggerHaptic();
  if (lastTapPos) spawnBurst(lastTapPos.x, lastTapPos.y);
  allItems = allItems.filter(i => i.code !== code);
  renderFilters();
  renderDeck();

  const reqAuthGen = typeof getOfflineAuthGeneration === "function" ? getOfflineAuthGeneration() : 0;
  const reqSession = typeof confirmedSession === "function" ? confirmedSession() : "";
  const reqEpoch = typeof steerAuthEpoch === "function" ? steerAuthEpoch() : "";
  const authLive = () => (typeof getOfflineAuthGeneration !== "function" || reqAuthGen === getOfflineAuthGeneration())
    && (!reqSession || typeof confirmedSession !== "function" || confirmedSession() === reqSession)
    && (!reqEpoch || typeof steerAuthEpoch !== "function" || steerAuthEpoch() === reqEpoch)
    && !(typeof steerSignedOut !== "undefined" && steerSignedOut);
  const idempotencyKey = typeof makeIdempotencyKey === "function" ? makeIdempotencyKey() : "";
  const enqueueOfflineSnooze = async (tried = false) => { // tried: as in decide(), api.js
    if (!authLive()) {
      return;
    }
    const summary = formatSnoozeUndoSummary(preset, label);
    const queued = await queueOfflineAction({
      endpoint: "/api/snooze",
      payload: { code, preset },
      label: summary,
      card_code: code,
      expectedAuthGen: reqAuthGen,
      expectedSession: reqSession || null,
      expectedEpoch: reqEpoch || null,
      idempotency_key: idempotencyKey,
      tried,
    });
    if (!queued || !authLive()) return;
    noteLinkDown();
    if (tried) return toast("Not confirmed. Steer will retry", null, 4500);
    showUndoToast(`${summary} · queued offline`, async () => {
      if (!authLive()) return;
      const removed = await cancelOfflineOutboxEntry(queued.id);
      if (!authLive()) return;
      if (removed) {
        if (savedItem && !allItems.some(i => i.code === code)) {
          allItems.unshift(savedItem);
          renderFilters();
          renderDeck();
        }
        toast("Removed from offline queue");
      } else {
        toast("Too late to undo. Move it back from Later.");
      }
    }, UNDO_WINDOW_MS);
  };

  if (linkIsDown()) {
    await enqueueOfflineSnooze();
    return;
  }

  try {
    const snoozeHeaders = { "Content-Type": "application/json" };
    if (idempotencyKey) snoozeHeaders["X-Idempotency-Key"] = idempotencyKey;
    const res = await fetchWithin("/api/snooze", {
      method: "POST",
      headers: snoozeHeaders,
      body: JSON.stringify({ code, preset })
    });
    if (res.status === 401) {
      if (typeof purgeOfflineDataOnAuthFailure === "function") await purgeOfflineDataOnAuthFailure();
      if (authLive() && savedItem && !allItems.some(i => i.code === code)) {
        allItems.unshift(savedItem);
        renderFilters();
        renderDeck();
      }
      toast("Session expired — please sign in again");
      return;
    }
    const rawText = typeof res.text === "function" ? await res.text() : "";
    if (!authLive()) return;
    let sData = {};
    try { sData = JSON.parse(rawText); } catch (_) {}
    if (!res.ok) throw new Error(sData.error || `HTTP ${res.status}`);
    const expectedUntil = (sData && typeof sData.snoozed_until === "string" && sData.snoozed_until)
      ? sData.snoozed_until : null;
    const expectedToken = (sData && typeof sData.snooze_token === "string" && sData.snooze_token)
      ? sData.snooze_token : null;
    showUndoToast(
      formatSnoozeUndoSummary(preset, label),
      () => { if (authLive()) unsnoozeCard(code, expectedUntil, expectedToken); },
      UNDO_WINDOW_MS,
    );
    await loadState(true);
  } catch (e) {
    if (!authLive()) return;
    if (typeof isFetchNetworkError === "function" && isFetchNetworkError(e)) {
      await enqueueOfflineSnooze(true);
      return;
    }
    toast("Snooze error: " + e.message);
    await loadState(true);
  }
}

// Kept for older cached markup; the shared receipt primitive owns the behaviour.
function toggleReplyReceipt(el) { toggleReceiptCard(el); }

async function unsnoozeCard(code, expectedSnoozedUntil = null, expectedSnoozeToken = null) {
  if (steerReadOnly()) return;
  try {
    const payload = { code };
    if (expectedSnoozedUntil) payload.expected_snoozed_until = expectedSnoozedUntil;
    if (expectedSnoozeToken) payload.expected_snooze_token = expectedSnoozeToken;
    const res = await fetch("/api/unsnooze", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload)
    });
    if (res.status === 409) {
      toast("Snooze already updated");
      await loadState(true);
      return;
    }
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    toast("Moved back to deck");
    await loadState(true);
  } catch (e) {
    toast("Error: " + e.message);
  }
}

// ---- Escape closes the topmost open layer (primitives.js router): sheets first, then pages ----
// Ranks: sheets >= 100 (Snooze over everything), then the Routine Inspector, Reader, Detail, and the two doors.
if (typeof registerEscapeLayer === "function") {
  const _byId = id => (typeof document !== "undefined" ? document.getElementById(id) : null);
  const _isOpenCls = id => Boolean(_byId(id) && _byId(id).classList.contains("open"));
  const _isShown = id => Boolean(_byId(id) && !_byId(id).hidden);
  const _call = name => () => { if (typeof globalThis[name] === "function") globalThis[name](); };
  [
    { name: "snooze", rank: 120, isOpen: () => _isOpenCls("snoozeBackdrop"), close: () => closeSnooze() },
    { name: "settings", rank: 110, isOpen: () => _isShown("settingsSheet"), close: _call("closeSettingsSheet") },
    { name: "balance", rank: 110, isOpen: () => _isShown("balanceSheet"), close: _call("closeBalanceSheet") },
    { name: "mix", rank: 110, isOpen: () => _isShown("mixSheet"), close: _call("closeMixSheet") },
    { name: "routine", rank: 60, isOpen: () => _isOpenCls("routinePage"), close: _call("closeRoutineInspector") },
    { name: "reader", rank: 55, isOpen: () => _isOpenCls("readerPage"), close: _call("closeReaderSheet") },
    { name: "detail", rank: 50, isOpen: () => _isOpenCls("detailPage"), close: () => closeDetail() },
    { name: "you", rank: 40, isOpen: () => _isOpenCls("youPage"), close: _call("youBack") },
    { name: "fleet", rank: 40, isOpen: () => _isOpenCls("sysPage"), close: _call("closeSystemPage") },
  ].forEach(registerEscapeLayer);
}
