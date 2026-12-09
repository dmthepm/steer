function _stripWirePrefix(raw) {
  if (typeof window !== "undefined" && window.SteerCore && typeof window.SteerCore.stripWirePrefix === "function") {
    return window.SteerCore.stripWirePrefix(raw);
  }
  const s = String(raw || "").trim();
  if (!s || /^(?:steer|note)$/i.test(s)) return "";
  return s.replace(/^(?:steer|note)\s*:\s*/i, "").trim();
}

function _formatReplyReceipt(item) {
  if (item && item.reply_receipt && typeof item.reply_receipt === "object" && typeof item.reply_receipt.actor_label === "string") {
    return item.reply_receipt;
  }
  if (typeof window !== "undefined" && window.SteerCore && typeof window.SteerCore.formatReplyReceipt === "function") {
    return window.SteerCore.formatReplyReceipt(item);
  }
  const raw = String((item && item.reply_text) || "").trim();
  if (!raw) return null;
  let actor = "You replied";
  let clean = raw;
  if (/^(?:steer|note)\s*:/i.test(raw) || /^(?:steer|note)$/i.test(raw)) {
    actor = "You replied";
    clean = _stripWirePrefix(raw);
  } else {
    const mDone = raw.match(/^done(?:\s*:\s*([\s\S]*))?$/i);
    const mAck = raw.match(/^(?:acknowledged|ack|got it)(?:\s*:\s*([\s\S]*))?$/i);
    const mYes = raw.match(/^(?:yes|approve|approved)(?:\s*:\s*([\s\S]*))?$/i);
    const mNo = raw.match(/^(?:no|reject|rejected|decline|declined)(?:\s*:\s*([\s\S]*))?$/i);
    const mHold = raw.match(/^(?:hold|held)(?:\s*:\s*([\s\S]*))?$/i);
    const mOpt = raw.match(/^([A-Za-z]|\d{1,2})\s*:\s*([\s\S]+)$/);
    if (mDone) { actor = "You marked Done"; clean = (mDone[1] || "").trim(); }
    else if (mAck) { actor = "You acknowledged"; clean = (mAck[1] || "").trim(); }
    else if (mYes) { actor = "You approved"; clean = (mYes[1] || "").trim(); }
    else if (mNo) { actor = "You declined"; clean = (mNo[1] || "").trim(); }
    else if (mHold) { actor = "You held"; clean = (mHold[1] || "").trim(); }
    else if (mOpt) { actor = `You chose ${mOpt[1].toUpperCase()}`; clean = mOpt[2].trim(); }
  }
  const st = String((item && item.status) || "").trim().toLowerCase();
  const dl = st === "delivered" ? "✓ Delivered" : (st === "answered" ? "Sending…" : (st ? st.charAt(0).toUpperCase() + st.slice(1) : ""));
  return { actor_label: actor, delivery_label: dl, clean_text: clean };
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

function renderThreadTurnsHtml(thread, code, owner) {
  const core = typeof window !== "undefined" ? window.SteerCore : null;
  const codes = new Set(thread.map(e => e.code));
  const rootCode = (thread.find(e => e.kind !== "dump" && !(e.parent_code && codes.has(e.parent_code))) || {}).code;
  const turnMeta = (e, o) => (core && typeof core.threadTurnMeta === "function" ? core.threadTurnMeta(e, o) : { word: "", icon: "" });
  return thread.map(entry => {
    const isCurrent = entry.code === code;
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
        <li data-thread-code="${esc(entry.code)}"><button class="thread-entry${isFolded ? " is-folded" : ""}" type="button" ${isCurrent ? 'aria-current="true"' : ""}
            onclick="openArchivedCard(this.parentNode.dataset.threadCode)">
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
        <li class="thread-you"><div class="thread-entry is-you">
          <span class="thread-code" aria-hidden="true"></span>
          <span class="thread-subject">
            ${_threadMetaHtml({ who: "You", glyph: you.icon ? intentIconHtml(you.icon) : "", word: you.word || "Steer", ts: entry.resolved_at })}
            <span class="thread-title">${esc(reply)}</span>
          </span>
        </div></li>`);
    }
    return rows.join("");
  }).join("");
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
  const dumpTarget = item.target_agent || ownerName(item.owner);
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
  const ackStatusTxt = (ackObj && typeof ackObj.status === "string") ? ackObj.status.trim() : "";
  const ackWhen = (ackStatusTxt && ackObj.at) ? relAge(ackObj.at) : "";
  const ackSender = (ackStatusTxt && typeof ackObj.sender === "string") ? ackObj.sender.trim() : "";
  const ackMetaParts = ["Agent update"];
  if (ackSender) ackMetaParts.push(ackSender);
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
            return `<div class="agent-update-history-item">
              ${hMeta ? `<div class="agent-update-history-meta">${esc(hMeta)}</div>` : ""}
              <div class="agent-update-history-text">${esc(h.status.trim())}</div>
            </div>`;
          }).join("")}
        </div>
      </details>` : "";
  const agentUpdateBannerHtml = ackStatusTxt ? `
    <div class="agent-update-banner" id="detailAgentUpdate">
      <div class="agent-update-top"><span class="agent-update-dot" aria-hidden="true"></span><span>${esc(ackMetaParts.join(" · "))}</span></div>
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
          return `<div class="gallery-slide">
            ${mc > 1 ? `<span class="gallery-count">${idx + 1} / ${mc}</span>` : ''}
            <img class="card-img${m.svg ? ' is-svg' : ''}" src="${esc(m.url)}" alt="Visual ${idx + 1}" loading="eager" decoding="sync" onclick='openLightboxUrls(${JSON.stringify(imgUrls)}, ${lbIdx})' />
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

  // Right column: the quiet cross-card `>_` (business cards only), then Snooze / Wake / the closed status.
  // Snooze drops its word to the clock alone when a long title squeezes the column (container query).
  const navSys = typeof navSystemButtonHtml === "function" ? navSystemButtonHtml(item) : "";
  const rightNavHtml = `<div class="nav-right">${navSys}${isClosed
    ? `<span class="drawer-status">${esc(item.status)}</span>`
    : (isSnoozed
        ? `<button class="nav-snooze" type="button" onclick="unsnoozeCard('${esc(item.code)}');closeDetail()">Wake</button>`
        : `<button class="nav-snooze" type="button" aria-label="Snooze" onclick="openSnooze('${esc(item.code)}')">${CLOCK_ICON}<span class="snooze-lbl"> Snooze</span></button>`)}</div>`;
  const thread = Array.isArray(item.thread) ? item.thread.filter(entry => CARD_CODE_RE.test(entry.code)) : [];
  const revisionsHtml = isAlertItem(item) ? "" : renderDetailRevisionsHtml(item);
  const threadHtml = thread.length > 1 ? `
    <section class="detail-thread" aria-labelledby="threadTitle">
      <h2 id="threadTitle">Thread</h2>
      <ol>${renderThreadTurnsHtml(thread, code, item.owner)}</ol>
    </section>` : "";
  const followUpHtml = isClosed && Object.hasOwn(OWNER_LABELS, item.owner) ? `
    <form class="detail-follow-up" id="detailFollowUp">
      <label for="followUpText">Add follow-up</label>
      <div class="fu-stashed-bar" id="followUpStashed" hidden></div>
      <div class="follow-up-box" id="followUpBox">
        <div class="composer-attach-bar" id="followUpAttachments"></div>
        <input id="followUpFiles" type="file" accept="image/*,.md,.markdown,.txt,text/markdown,text/plain" multiple hidden />
        <div class="composer-row">
          <button class="attach-circle" id="followUpAttach" type="button" aria-label="Attach image or file" title="Attach image or file"><svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg></button>
          <div class="composer-input-wrap"><textarea id="followUpText" rows="1" placeholder="Write a note to ${esc(ownerName(item.owner))}…"></textarea></div>
          <button class="send-circle" id="followUpSend" type="submit" aria-label="Send follow-up" title="Send follow-up" disabled><svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M12 19V5"/><path d="M5 12l7-7 7 7"/></svg></button>
        </div>
      </div>
    </form>` : "";
  const actionsSectionHtml = isClosed ? "" : `
        <div class="detail-actions" id="detailActions">
          ${renderActionControls(item, true)}
          <div class="steer-box" id="detail-steer-box">
            ${renderQuickSteerRow(item, true)}
            <textarea id="detail-steer-in" rows="3" placeholder="Dictate or write how you want this handled…"></textarea>
            <div class="steer-attach-bar" id="detail-steer-att"></div>
            <input id="detail-steer-file" type="file" accept="image/*,.md,.markdown,.txt,text/markdown,text/plain" multiple style="display:none" onchange="handleSteerFileChange('detail', this)" />
            <div class="steer-footer">
              <div class="steer-footer-left">
                <button class="steer-attach-btn" id="detail-steer-attach-btn" type="button" aria-label="Attach image or file" title="Attach image or file" onclick="pickSteerFiles('detail')">
                  <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>
                </button>
                <button class="btn-cancel" type="button" onclick="toggleDetailSteer()">Cancel</button>
              </div>
              <button class="btn-steer-send" type="button" onclick="captureTap(event);sendDetailSteer('${esc(item.code)}')">Send steer</button>
            </div>
          </div>
        </div>`;

  // The note goes to both legs, so name both recipients before typing (local tools alone for its own cards).
  const fixResendTo = item.owner === LOCAL_OWNER && item.target_agent === TOOLS_ROLE
    ? "Tools" : `${ownerName(item.owner)} + Tools`;
  const fixResendHtml = isDump ? "" : `
        <div class="fix-resend" id="fixResend">
          <button class="btn-fix-resend" id="fixResendBtn" type="button" aria-expanded="false" aria-controls="fixResendConfirm">
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><polyline points="1 4 1 10 7 10"/><path d="M3.5 15a9 9 0 1 0 2.1-9.4L1 10"/></svg>
            Fix &amp; resend
          </button>
          <form class="fix-resend-confirm" id="fixResendConfirm" hidden>
            <input id="fixResendNote" type="text" maxlength="500" autocomplete="off" enterkeyhint="send" placeholder="Optional note for ${esc(fixResendTo)}…" aria-label="Optional note, sent to ${esc(fixResendTo)}" />
            <button class="btn-fix-send" id="fixResendSend" type="submit">Send flag</button>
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
        ${alertSev.key !== "resolved" && isSentryAlert(alertMeta) ? `<div class="alert-closeout-bar" style="margin-top:4px"><button class="btn-alert-closeout" type="button" onclick="requestSentryCloseout('${esc(item.code)}', this)">Ask agent to close in Sentry</button></div>` : ""}
      </div>
      ${renderAlertBreakdownHtml(item, alertMeta, true)}
      ${extraLinksHtml}
      ${renderAlertTimelineHtml(alertMeta)}`;
  })() : "";
  const bodyBlock = (isAlert || isAction) ? { html: "", folded: false } : renderBodyBlockHtml(item.body, item);
  const actionDetailHtml = isAction && typeof renderActionBodyHtml === "function"
    ? renderActionBodyHtml(item, true) : "";
  const detailCtxHtml = isAlert
    ? ((item.context && String(item.context).trim()) ? renderContextBlockHtml(item.context, item, false) : "")
    : ((!isDump || item.context) ? renderContextBlockHtml(item.context, item, bodyBlock.folded) : "");
  const navBadgesHtml = isAlert
    ? `<span class="alert-sev-badge is-${alertSev.key}">${esc(alertSev.label)}</span><span class="alert-kind-pill">Alert</span>`
    : (isAction
        ? `<span class="action-kind-pill">Action</span>${renderRevPillHtml(item)}`
        : `${item.urgency === "urgent" ? '<span class="badge-urgent">Urgent</span>' : ''}${renderRevPillHtml(item)}`);
  const conflictRow = (opts && opts.offlineConflict)
    || (typeof offlineOutboxCache !== "undefined" && Array.isArray(offlineOutboxCache)
      ? offlineOutboxCache.find(r => r && (r.status === "conflict" || r.status === "failed") && String(r.card_code || "").toUpperCase() === String(code || "").toUpperCase())
      : null);
  const conflictBannerHtml = conflictRow ? `
    <div class="detail-offline-conflict" id="detailOfflineConflict">
      <div class="detail-offline-conflict-top">Offline action needs review</div>
      <div class="detail-offline-conflict-body">${esc(conflictRow.label || "Queued action")} · ${esc(conflictRow.conflict_message || "Needs review")}</div>
      <div class="detail-offline-conflict-actions">
        <button class="offline-conflict-btn" type="button" id="detailDiscardConflictBtn">Discard offline action</button>
      </div>
    </div>` : "";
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
        ${isDump ? `<h1 class="subject" style="font-size:19px;margin-bottom:8px">${esc(item.subject && item.subject !== DUMP_SUBJECT_SENTINEL ? item.subject : "Thought dump")}</h1>` : (item.subject ? `<h1 class="subject" style="font-size:19px;margin-bottom:8px">${esc(item.subject)}</h1>` : '')}
        ${isAlert ? alertDetailHtml : (isAction ? `${actionDetailHtml}${linksHtml}` : `${bodyBlock.html}${linksHtml}`)}
        ${galleryHtml}
        ${detailCtxHtml}
        ${actionsSectionHtml}
        ${revisionsHtml}
        ${threadHtml}
        ${skillRefFooterHtml(item)}
        <button class="detail-hide-waiting" id="detailHideWaiting" type="button" ${canHideWaiting(code) ? '' : 'hidden'} onclick="dismissWaiting(this, '${esc(code)}')">Hide from Working</button>
        ${fixResendHtml}
        <div class="ctx-meta-line">${esc(item.target_agent || ownerName(item.owner))} · ${esc(item.code)} · ${esc(created)}</div>
        ${followUpHtml}
      </div>
    </div>`;

  delete steerAttachments["detail"];
  delete steerLinks["detail"];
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
  if (followUpHtml) bindFollowUpComposer(item);
  if (fixResendHtml) bindFixResend(item);
  const ta = document.getElementById("detail-steer-in");
  if (ta) {
    ta.addEventListener("input", () => {
      ta.style.height = "auto";
      ta.style.height = Math.min(240, Math.max(96, ta.scrollHeight)) + "px";
    });
    bindSteerInput(ta, "detail", () => sendDetailSteer(item.code));
  }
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
  delete steerAttachments["detail"];
  delete steerLinks["detail"];
  _hideDetailPage();
  _syncBodyOverflow();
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
    tracking = false;
    dragging = false;
    page.classList.remove("dragging");
    if (dx > 85) onClose();
    else page.style.transform = "";
    dx = 0;
  }, {passive: true});
  page.addEventListener("touchcancel", () => {
    if (!tracking) return;
    tracking = false;
    dragging = false;
    dx = 0;
    page.classList.remove("dragging");
    page.style.transform = "";
  }, {passive: true});
}

function toggleDetailLinks(btn, extraCount) {
  const box = document.getElementById("detailExtraLinks");
  if (!box) return;
  const open = box.classList.toggle("open");
  btn.textContent = open
    ? "Show fewer ▴"
    : `+${extraCount} more ${extraCount === 1 ? 'link' : 'links'} ▾`;
}

function toggleDetailSteer() {
  const boxWrap = document.getElementById("detailActions");
  const box = document.getElementById("detail-steer-box");
  const opening = !boxWrap.classList.contains("steering");
  boxWrap.classList.toggle("steering", opening);
  box.classList.toggle("open", opening);
  if (opening) {
    const ta = document.getElementById("detail-steer-in");
    try { ta.focus({ preventScroll: true }); } catch (_) { ta.focus(); }
    scheduleInputAboveKeyboard(ta);
  } else {
    clearSteerAttachments("detail");
  }
}

async function sendDetailSteer(code) {
  const note = document.getElementById("detail-steer-in").value.trim();
  const atts = (steerAttachments["detail"] || []).slice();
  const links = (steerLinks["detail"] || []).slice();
  if (!note && !atts.length && !links.length) return;
  clearSteerAttachments("detail");
  await decide(code, "steer", note, atts, links, { intent: "steer" });
}

function toggleSteer(code) {
  const box = document.getElementById("steer-box-" + code);
  box.classList.toggle("open");
  if (box.classList.contains("open")) {
    const ta = document.getElementById("steer-in-" + code);
    try { ta.focus({ preventScroll: true }); } catch (_) { ta.focus(); }
    scheduleInputAboveKeyboard(ta);
  } else {
    clearSteerAttachments(code);
  }
}

async function sendSteer(code) {
  const inp = document.getElementById("steer-in-" + code);
  const note = inp.value.trim();
  const atts = (steerAttachments[code] || []).slice();
  const links = (steerLinks[code] || []).slice();
  if (!note && !atts.length && !links.length) return;
  clearSteerAttachments(code);
  await decide(code, "steer", note, atts, links, { intent: "steer" });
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
  snoozeTargetCode = code;
  const grid = document.getElementById("snoozeGrid");
  grid.innerHTML = computeSnoozePreviews().map(p => `
    <button class="snooze-opt" type="button" onclick="confirmSnooze(event, '${p.key}', '${esc(p.label)}')">
      <span>${esc(p.label)}</span>
      <span class="snooze-sub">${esc(p.sub)}</span>
    </button>`).join("");
  document.getElementById("snoozeBackdrop").classList.add("open");
  if (typeof _syncBodyOverflow === "function") _syncBodyOverflow();
}

function closeSnooze() {
  snoozeTargetCode = null;
  document.getElementById("snoozeBackdrop").classList.remove("open");
  if (typeof _syncBodyOverflow === "function") _syncBodyOverflow();
}

async function confirmSnooze(ev, preset, label) {
  const code = snoozeTargetCode;
  captureTap(ev);
  closeSnooze();
  closeDetail();
  if (!code) return;
  const savedItem = allItems.find(i => i.code === code) || null;
  triggerHaptic();
  if (lastTapPos) spawnBurst(lastTapPos.x, lastTapPos.y);
  allItems = allItems.filter(i => i.code !== code);
  renderFilters();
  renderDeck();

  const reqAuthGen = typeof getOfflineAuthGeneration === "function" ? getOfflineAuthGeneration() : 0;
  const idempotencyKey = typeof makeIdempotencyKey === "function" ? makeIdempotencyKey() : "";
  const enqueueOfflineSnooze = async () => {
    if (typeof getOfflineAuthGeneration === "function" && reqAuthGen !== getOfflineAuthGeneration()) {
      return;
    }
    const summary = formatSnoozeUndoSummary(preset, label);
    const queued = await queueOfflineAction({
      endpoint: "/api/snooze",
      payload: { code, preset },
      label: summary,
      card_code: code,
      expectedAuthGen: reqAuthGen,
      idempotency_key: idempotencyKey,
    });
    if (!queued) return;
    offlineModeActive = true;
    renderOfflineStrip();
    showUndoToast(`${summary} · queued offline`, async () => {
      const removed = await cancelOfflineOutboxEntry(queued.id);
      if (removed) {
        if (savedItem && !allItems.some(i => i.code === code)) {
          allItems.unshift(savedItem);
          renderFilters();
          renderDeck();
        }
        toast("Removed from offline queue");
      } else {
        toast("Already syncing");
      }
    }, UNDO_WINDOW_MS);
  };

  if (typeof isDeviceOffline === "function" && isDeviceOffline()) {
    await enqueueOfflineSnooze();
    return;
  }

  try {
    const snoozeHeaders = { "Content-Type": "application/json" };
    if (idempotencyKey) snoozeHeaders["X-Idempotency-Key"] = idempotencyKey;
    const res = await fetch("/api/snooze", {
      method: "POST",
      headers: snoozeHeaders,
      body: JSON.stringify({ code, preset })
    });
    if (res.status === 401) {
      if (typeof purgeOfflineDataOnAuthFailure === "function") await purgeOfflineDataOnAuthFailure();
      if (savedItem && !allItems.some(i => i.code === code)) {
        allItems.unshift(savedItem);
        renderFilters();
        renderDeck();
      }
      toast("Session expired — please sign in again");
      return;
    }
    const rawText = typeof res.text === "function" ? await res.text() : "";
    let sData = {};
    try { sData = JSON.parse(rawText); } catch (_) {}
    if (!res.ok) throw new Error(sData.error || `HTTP ${res.status}`);
    const expectedUntil = (sData && typeof sData.snoozed_until === "string" && sData.snoozed_until)
      ? sData.snoozed_until : null;
    const expectedToken = (sData && typeof sData.snooze_token === "string" && sData.snooze_token)
      ? sData.snooze_token : null;
    showUndoToast(
      formatSnoozeUndoSummary(preset, label),
      () => unsnoozeCard(code, expectedUntil, expectedToken),
      UNDO_WINDOW_MS,
    );
    await loadState(true);
  } catch (e) {
    if (typeof isFetchNetworkError === "function" && isFetchNetworkError(e)) {
      await enqueueOfflineSnooze();
      return;
    }
    toast("Snooze error: " + e.message);
    await loadState(true);
  }
}

// Kept for older cached markup; the shared receipt primitive owns the behaviour.
function toggleReplyReceipt(el) { toggleReceiptCard(el); }

async function unsnoozeCard(code, expectedSnoozedUntil = null, expectedSnoozeToken = null) {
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
    toast("Back on deck");
    await loadState(true);
  } catch (e) {
    toast("Error: " + e.message);
  }
}
