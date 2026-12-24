/* ---- Visible feedback (WebKit does not implement Vibration API: bugs.webkit.org/show_bug.cgi?id=288846) ---- */
function triggerHaptic() {
  try {
    const lbl = document.getElementById("hapticLabel");
    if (lbl) lbl.click();
  } catch (_) {}
}

function clearShownNotification(code) {
  const clean = String(code || "").trim().toUpperCase();
  if (!CARD_CODE_RE.test(clean)) return;
  if (!("serviceWorker" in navigator) || !navigator.serviceWorker.controller) return;
  try {
    navigator.serviceWorker.controller.postMessage({ type: "clear-notification", code: clean });
  } catch (_) {}
}

function spawnBurst(x, y) {
  const cx = (typeof x === "number" && x > 0) ? x : window.innerWidth / 2;
  const cy = (typeof y === "number" && y > 0) ? y : window.innerHeight * 0.65;
  const wrap = document.createElement("div");
  wrap.className = "burst-layer";
  wrap.style.left = cx + "px";
  wrap.style.top = cy + "px";
  const ring = document.createElement("div");
  ring.className = "burst-ring";
  wrap.appendChild(ring);
  const count = 8;
  for (let i = 0; i < count; i++) {
    const angle = (Math.PI * 2 * i) / count + (Math.random() * 0.25 - 0.12);
    const dist = 24 + Math.random() * 14;
    const dot = document.createElement("div");
    dot.className = "burst-dot";
    dot.style.setProperty("--dx", (Math.cos(angle) * dist).toFixed(1) + "px");
    dot.style.setProperty("--dy", (Math.sin(angle) * dist).toFixed(1) + "px");
    wrap.appendChild(dot);
  }
  document.body.appendChild(wrap);
  setTimeout(() => wrap.remove(), 460);
}

function captureTap(ev) {
  if (ev && typeof ev.clientX === "number" && ev.clientX > 0) {
    lastTapPos = { x: ev.clientX, y: ev.clientY };
  } else if (ev && ev.currentTarget && ev.currentTarget.getBoundingClientRect) {
    const r = ev.currentTarget.getBoundingClientRect();
    lastTapPos = { x: r.left + r.width / 2, y: r.top + r.height / 2 };
  }
}

/* ---- Toast with optional action button (Undo / View) ---- */
// HS226: the flick-up gesture is the shared bindSwipeUpDismiss primitive (primitives.js).
function _resetToastSwipe(el) {
  if (typeof resetSwipeUp === "function") resetSwipeUp(el);
}

function bindToastSwipe() {
  const el = document.getElementById("toast");
  if (!el || typeof bindSwipeUpDismiss !== "function") return;
  bindSwipeUpDismiss(el, () => el.classList.remove("show", "has-undo", "has-countdown"), {
    onDismissStart: () => {
      clearTimeout(el._t);
      if (typeof _activeUndoSeq === "number") _activeUndoSeq += 1;
    },
  });
}

function toast(msg, actionFn = null, durationMs = 2600, actionLabel = "Undo") {
  if (typeof _activeUndoSeq === "number") _activeUndoSeq += 1;
  const el = document.getElementById("toast");
  if (!el) return;
  bindToastSwipe();
  clearTimeout(el._t);
  _resetToastSwipe(el);
  el.classList.remove("has-undo", "has-countdown");
  if (actionFn) {
    el.innerHTML = `<span class="toast-msg">${esc(msg)}</span><button class="toast-undo" type="button">${esc(actionLabel)}</button>`;
    el.querySelector(".toast-undo").onclick = () => {
      clearTimeout(el._t);
      el.classList.remove("show", "has-undo", "has-countdown");
      actionFn();
    };
    el.classList.add("has-undo");
  } else {
    el.innerHTML = `<span class="toast-msg">${esc(msg)}</span>`;
  }
  el.classList.add("show");
  el._t = setTimeout(() => el.classList.remove("show", "has-undo", "has-countdown"), durationMs);
}

async function ackInAppNotifications(eventKeys) {
  if (!pushEndpoint || !eventKeys || !eventKeys.length) return;
  try {
    await fetch("/api/notify/ack", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ endpoint: pushEndpoint, event_keys: eventKeys }),
    });
  } catch (_) {}
}

async function handlePendingInApp(pending) {
  if (document.visibilityState !== "visible") return [];
  const list = Array.isArray(pending)
    ? pending.filter(p => p && p.code && p.event_key && !inAppToastedCodes.has(p.event_key))
    : [];
  if (!list.length) return [];
  const codes = list.map(p => p.code);
  const eventKeys = list.map(p => p.event_key);
  eventKeys.forEach(k => inAppToastedCodes.add(k));
  const top = list[0];
  const msg = list.length === 1
    ? `${top.title || "Steer"} · ${top.body || top.code}`
    : `${list.length} new updates · ${top.title || "Steer"}`;
  // Single visible in-app toast with 1-tap jump; acknowledges exact event_keys to server so only displayed events cancel fallback
  toast(msg, () => focusCard(top.code), 5000, "View");
  await ackInAppNotifications(eventKeys);
  return codes;
}

async function reportPresence(visible) {
  if (!pushEndpoint) return;
  try {
    const res = await fetch("/api/presence", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ endpoint: pushEndpoint, visible: Boolean(visible) }),
      keepalive: !visible,
    });
    if (visible && res.ok) {
      const data = await res.json().catch(() => ({}));
      if (data.pending_in_app && data.pending_in_app.length) {
        await handlePendingInApp(data.pending_in_app);
        loadState(true);
      }
    }
  } catch (_) {}
}

function relAge(iso) {
  const mins = Math.max(0, Math.round((Date.now() - Date.parse(iso)) / 60000));
  if (mins < 1) return "just now";
  if (mins < 60) return mins + "m ago";
  const hrs = Math.round(mins / 60);
  if (hrs < 48) return hrs + "h ago";
  return Math.round(hrs / 24) + "d ago";
}

function formatWakeTime(iso) {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, { weekday: "short", hour: "numeric", minute: "2-digit" });
}

function esc(s) {
  return (s || "").replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

/* ---- Brand Icons (Linear, Project Cube, GitHub, AI Link, Sentry, Cloudflare, Clock) ---- */
const LINEAR_ICON = `<svg width="12" height="12" viewBox="0 0 100 100" fill="currentColor" aria-hidden="true"><path d="M1.2 61.5c-.2-.9.9-1.5 1.5-.9l36.7 36.7c.6.6 0 1.7-.9 1.5C20.2 94.7 5.3 79.8 1.2 61.5zm-.9-13.2c0-.5.6-.8 1-.4L52.1 98.7c.4.4.1 1-.4 1-1.9.1-3.8.2-5.7.1C21.3 98.4 1.6 78.7.2 54c-.1-1.9 0-3.8.1-5.7zm4.8-15.6c.2-.5.9-.6 1.2-.2l61.2 61.2c.4.4.3 1-.2 1.2-2.7 1.3-5.6 2.3-8.5 3.1-.5.1-1 0-1.3-.3L2.3 42.5c-.3-.3-.4-.8-.3-1.3.8-2.9 1.8-5.8 3.1-8.5zm9.9-14.2c.4-.4 1-.4 1.4 0l65.1 65.1c.4.4.4 1 0 1.4-2.1 2.2-4.5 4.2-7 6-.4.3-1 .2-1.3-.1L9.1 26.8c-.3-.3-.4-.9-.1-1.3 1.8-2.5 3.8-4.9 6-7zm15.2-11c19.5-11 44.6-7.7 60.5 8.2s19.2 41 8.2 60.5c-.3.5-1 .6-1.4.2L23.6 2.5c-.4-.4-.3-1.1.2-1.4 2.1-1.2 4.2-2.2 6.4-3.1z"/></svg>`;
const PROJECT_ICON = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/><polyline points="3.27 6.96 12 12.01 20.73 6.96"/><line x1="12" y1="22.08" x2="12" y2="12"/></svg>`;
const GH_ICON = `<svg width="12" height="12" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27s1.36.09 2 .27c1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.01 8.01 0 0 0 16 8c0-4.42-3.58-8-8-8z"/></svg>`;
const SENTRY_ICON = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3L2 20h5a5 5 0 0 1 5-5"/><path d="M12 3l10 17h-5"/><path d="M12 11a9 9 0 0 1 9 9"/></svg>`;
const CF_ICON = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M17.5 19H7a5 5 0 0 1-.5-9.98A6 6 0 0 1 18 10a4 4 0 0 1-.5 9z"/></svg>`;
const EXT_ICON = `<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7 17L17 7"/><path d="M7 7h10v10"/></svg>`;
const CLOCK_ICON = `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><polyline points="12 7 12 12 15 14"/></svg>`;
const COPY_ICON = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>`;
const CHECK_SM_ICON = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>`;

async function copyCodeBlock(ev, btn) {
  if (ev && typeof ev.stopPropagation === "function") ev.stopPropagation();
  if (!btn || typeof btn.closest !== "function") return;
  const wrap = btn.closest(".code-block");
  const pre = wrap ? wrap.querySelector("pre") : null;
  const text = pre ? String(pre.textContent || "") : "";
  if (!text) return;
  let ok = false;
  try {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      await navigator.clipboard.writeText(text);
      ok = true;
    }
  } catch (_) {}
  if (!ok) {
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.style.cssText = "position:fixed;top:-9999px;left:-9999px;opacity:0;";
      document.body.appendChild(ta);
      ta.focus();
      ta.setSelectionRange(0, ta.value.length);
      ok = !!(document.execCommand && document.execCommand("copy"));
      ta.remove();
    } catch (_) {}
  }
  if (ok) {
    triggerHaptic();
    clearTimeout(btn._copyT);
    btn.classList.add("is-copied");
    btn.innerHTML = `${CHECK_SM_ICON}<span>Copied</span>`;
    btn._copyT = setTimeout(() => {
      btn.classList.remove("is-copied");
      btn.innerHTML = `${COPY_ICON}<span>Copy</span>`;
    }, 1800);
  } else {
    toast("Copy failed — long-press to select text");
  }
}

function linkBrand(url, kind) {
  const u = String(url || "").toLowerCase();
  if (kind === "project" || /linear\.app\/[^/]+\/project\//.test(u)) return { icon: PROJECT_ICON, cls: "is-linear", host: "Linear" };
  if (u.includes("linear.app")) return { icon: LINEAR_ICON, cls: "is-linear", host: "Linear" };
  if (u.includes("github.com")) return { icon: GH_ICON, cls: "is-gh", host: "GitHub" };
  if (u.includes("sentry.io")) return { icon: SENTRY_ICON, cls: "is-sentry", host: "Sentry" };
  if (u.includes("cloudflare.com")) return { icon: CF_ICON, cls: "is-cf", host: "Cloudflare" };
  return { icon: EXT_ICON, cls: "", host: "" };
}

function linkIcon(lk) {
  return linkBrand(lk && lk.url, lk && lk.kind).icon;
}

/* ---- Pasted links become attachment chips (client-only labels, zero fetches); SteerCore screens them ---- */
function safeHttpUrl(url) { return window.SteerCore.safeHttpUrl(url); }

function linkChipInfo(url) {
  let u;
  try { u = new URL(String(url || "")); } catch (_) { return { label: "Link", brand: "link" }; }
  const host = u.hostname.toLowerCase();
  const segs = u.pathname.split("/").filter(Boolean).map(sg => { try { return decodeURIComponent(sg); } catch (_) { return sg; } });
  if (host === "linear.app" || host.endsWith(".linear.app")) {
    if (segs[1] === "issue" && /^[A-Za-z][A-Za-z0-9]{0,9}-\d{1,7}$/.test(segs[2] || "")) {
      return { label: segs[2].toUpperCase() + (u.hash.startsWith("#comment-") ? " · comment" : ""), brand: "linear" };
    }
    if (segs[1] === "project" && segs[2]) {
      return { label: "Project " + segs[2].replace(/-[0-9a-f]{8,}$/, "").replace(/-/g, " ").slice(0, 40), brand: "linear" };
    }
    return { label: "Linear", brand: "linear" };
  }
  if (host === "github.com" || host === "www.github.com") {
    if (segs[2] === "pull" && /^\d+$/.test(segs[3] || "")) return { label: "PR #" + segs[3], brand: "github" };
    if (segs[2] === "issues" && /^\d+$/.test(segs[3] || "")) return { label: "#" + segs[3], brand: "github" };
    if (segs[2] === "commit" && /^[0-9a-f]{7,40}$/i.test(segs[3] || "")) {
      return { label: segs[1] + "@" + segs[3].slice(0, 7).toLowerCase(), brand: "github" };
    }
    return { label: segs.slice(0, 2).join("/") || "GitHub", brand: "github" };
  }
  if (host === "sentry.io" || host.endsWith(".sentry.io")) {
    const at = segs.indexOf("issues");
    if (at >= 0 && segs[at + 1]) return { label: "Issue " + segs[at + 1].slice(0, 24), brand: "sentry" };
    return { label: host, brand: "sentry" };
  }
  const bare = host.replace(/^www\./, "");
  const tail = segs.length ? segs[segs.length - 1].slice(0, 32) : "";
  return { label: tail ? `${bare}/${segs.length > 1 ? "…/" : ""}${tail}` : bare, brand: "link" };
}

const LINK_BRAND_ICON = { linear: () => LINEAR_ICON, github: () => GH_ICON, sentry: () => SENTRY_ICON };
const LINK_BRAND_CLASS = { linear: "is-linear", github: "is-gh", sentry: "is-sentry" };
const PLAIN_LINK_ICON = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>`;

// Built with createElement/textContent only: the URL and label never pass through innerHTML.
// The icon is one of the fixed SVG constants above, never derived from the URL.
function buildLinkChip(url, onRemove) {
  const info = linkChipInfo(url);
  const chip = document.createElement("div");
  chip.className = "att-link" + (LINK_BRAND_CLASS[info.brand] ? " " + LINK_BRAND_CLASS[info.brand] : "");
  chip.title = url;
  const icon = document.createElement("span");
  icon.className = "att-link-icon";
  icon.innerHTML = (LINK_BRAND_ICON[info.brand] || (() => PLAIN_LINK_ICON))();
  const lbl = document.createElement("span");
  lbl.className = "att-link-lbl";
  lbl.textContent = info.label;
  const rm = document.createElement("button");
  rm.type = "button";
  rm.className = "att-rm";
  rm.setAttribute("aria-label", "Remove link");
  rm.textContent = "×";
  rm.addEventListener("click", e => { e.preventDefault(); e.stopPropagation(); onRemove(); });
  chip.append(icon, lbl, rm);
  return chip;
}

function appendLinkChips(bar, links, onRemoveAt) {
  links.forEach((url, idx) => bar.appendChild(buildLinkChip(url, () => onRemoveAt(idx))));
}

function addAttachedLink(links, url) {
  if (links.includes(url)) return "duplicate";
  if (links.length >= window.SteerCore.MAX_ATTACHED_LINKS) return "full";
  links.push(url);
  return "added";
}

// Returns true when the paste was one URL and became a chip (default paste prevented).
function _clipboardLinkCandidate(cd) {
  if (!cd || typeof cd.getData !== "function") return "";
  const plain = String(cd.getData("text/plain") || "").trim();
  if (plain) return plain;
  const uriList = String(cd.getData("text/uri-list") || "");
  for (const rawLine of uriList.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (line && !line.startsWith("#")) return line;
  }
  return "";
}

function _attachParsedLink(raw, links, { onReject = null } = {}) {
  const core = window.SteerCore;
  if (/^https?:/i.test(raw) && !/\s/.test(raw) && core.linkHasBackslash(raw)) {
    if (onReject) onReject("backslash");
    toast("That link has a backslash in it — not attached. Paste the plain https:// link.", null, 4500);
    return { handled: true, added: false, rejected: true };
  }
  const url = core.parsePastedLink(raw);
  if (!url) return { handled: false, added: false, rejected: false };
  if (core.linkSecretReason(url)) {
    if (onReject) onReject("secret");
    // Never attach or insert it as text: the server holds or refuses credential-bearing links anyway.
    toast(`That link carries a token or secret — not attached. Send it through ${LOCAL_OWNER} directly.`, null, 4500);
    return { handled: true, added: false, rejected: true };
  }
  const outcome = addAttachedLink(links, url);
  if (outcome === "full") toast(`Max ${core.MAX_ATTACHED_LINKS} links per message`);
  else if (outcome === "duplicate") toast("Link already attached");
  else triggerHaptic();
  return { handled: true, added: outcome === "added", full: outcome === "full", rejected: false };
}

function interceptLinkPaste(e, links) {
  const cd = e && e.clipboardData;
  const pasted = _clipboardLinkCandidate(cd);
  if (!pasted) return false;
  if (/^file:\/\//i.test(pasted) && !/\s/.test(pasted)) {
    e.preventDefault();
    toast("That only pasted a local file path — save to Files, then tap + to attach.", null, 4500);
    return true;
  }
  const res = _attachParsedLink(pasted, links);
  if (!res.handled) return false;
  e.preventDefault();
  return true;
}

// D230: iOS QuickType / Universal Clipboard / inline pastes can bypass paste.clipboardData and fire
// input(inputType="insertFromPaste") directly into the textarea. Promote standalone https?:// tokens
// into link chips using the exact same parse + secret screen while keeping surrounding prose intact.
const _INLINE_URL_TOKEN_RE = /(^|\s)(https?:\/\/\S+)(?=\s|$)/gi;
function promoteInlinePastedLinks(textarea, links, inputEvent) {
  if (!textarea || !Array.isArray(links)) return false;
  const it = inputEvent && typeof inputEvent.inputType === "string" ? inputEvent.inputType : "";
  if (it !== "insertFromPaste" && it !== "insertFromDrop") return false;
  if (inputEvent && typeof inputEvent.data === "string" && inputEvent.data && !/https?:\/\//i.test(inputEvent.data)) {
    return false;
  }
  const val = String(textarea.value || "");
  if (!/https?:\/\//i.test(val)) return false;
  let changed = false;
  const nextVal = val.replace(_INLINE_URL_TOKEN_RE, (match, lead, rawToken) => {
    // Trim common trailing sentence punctuation outside the URL path, preserving balanced (...) paths.
    let candidate = rawToken;
    let trail = "";
    while (candidate.length > 0) {
      const ch = candidate[candidate.length - 1];
      if (ch === ")") {
        const opens = (candidate.match(/\(/g) || []).length;
        const closes = (candidate.match(/\)/g) || []).length;
        if (closes <= opens) break;
      } else if (!/[.,;:!?]/.test(ch)) {
        break;
      }
      trail = ch + trail;
      candidate = candidate.slice(0, -1);
    }
    const res = _attachParsedLink(candidate, links);
    if (!res.handled || res.full) return match;
    changed = true;
    return trail ? `${lead}${trail}` : lead;
  });
  if (!changed) return false;
  const cleaned = nextVal.replace(/[ \t]{2,}/g, " ").replace(/^[ \t]+|[ \t]+$/gm, (m, off, str) => {
    // Preserve a single trailing space if user typed "So " right before pasting.
    return off + m.length === str.length && str.trim().length > 0 ? " " : "";
  });
  textarea.value = cleaned.trim() ? cleaned : "";
  return true;
}

function linkChipsHtml(links) {
  return (links || []).map(lk => {
    const href = safeHttpUrl(lk && lk.url);
    if (!href) return "";
    const info = linkChipInfo(href);
    const icon = (LINK_BRAND_ICON[info.brand] || (() => PLAIN_LINK_ICON))();
    const lbl = String((lk && lk.label) || info.label);
    return `<a class="link-chip" href="${esc(href)}" title="${esc(href)}" target="_blank" rel="noopener noreferrer">${icon}<span class="link-lbl">${esc(lbl)}</span></a>`;
  }).join("");
}

function formatLinkLabel(lk, isP) {
  let s = String((lk && lk.label) || "").trim();
  const fromUrl = (!s || /^https?:\/\//i.test(s)) && Boolean(lk && lk.url);
  if (fromUrl) {
    const info = linkChipInfo(lk.url);
    if (info && info.label) s = info.label;
  }
  if (isP) {
    s = s.replace(/\s*\([A-Z]{1,6}(?:-[A-Z0-9]{1,8}){1,3}\)\s*$/i, "").trim();
    if (fromUrl && /^Project\s+/i.test(s)) {
      s = s.replace(/^Project\s+/i, "");
      if (s) s = s.charAt(0).toUpperCase() + s.slice(1);
    }
  }
  return s;
}

let dumpAttachments = [];
let dumpLinks = [];
let composerExpanded = false;
const steerAttachments = {};
const steerLinks = {};

// Card replies (the reply dock) keep files and links per card code; the dock renders them in #steer-att-<code>.
function _steerBarId(key) { return "steer-att-" + key; }
function _steerInputId(key) { return "steer-in-" + key; }
function renderSteerAttachments(key) {
  const bar = document.getElementById(_steerBarId(key));
  const list = steerAttachments[key] || [];
  const links = steerLinks[key] || [];
  if (!bar) return;
  if (!list.length && !links.length) {
    bar.innerHTML = "";
    bar.classList.remove("has-files");
    return;
  }
  bar.classList.add("has-files");
  bar.innerHTML = attachmentChipsHtml(list);
  bindAttachmentBar(bar, list, idx => removeSteerAttachment(key, idx));
  appendLinkChips(bar, links, idx => {
    links.splice(idx, 1);
    if (!links.length) delete steerLinks[key];
    renderSteerAttachments(key);
  });
}
function removeSteerAttachment(key, idx) {
  const list = steerAttachments[key];
  if (!list) return;
  list.splice(idx, 1);
  if (!list.length) delete steerAttachments[key];
  renderSteerAttachments(key);
}
async function addSteerFiles(key, fileList) {
  if (!steerAttachments[key]) steerAttachments[key] = [];
  const list = steerAttachments[key];
  const added = await readDumpFiles(fileList, list);
  if (!list.length) delete steerAttachments[key];
  if (added) {
    triggerHaptic();
    renderSteerAttachments(key);
    const ta = document.getElementById(_steerInputId(key));
    if (ta) ta.focus();
  }
}

function bindSubmitShortcut(textarea, submit) {
  textarea.addEventListener("keydown", e => {
    if (e.isComposing || e.key !== "Enter" || !(e.metaKey || e.ctrlKey)) return;
    e.preventDefault();
    if (!e.repeat) return submit();
  });
}

// Pasted screenshots attach to the card's reply; a pasted link becomes a chip. (Send keys belong to the dock.)
function clipboardFiles(data) {
  if (data?.files?.length) return Array.from(data.files);
  return Array.from(data?.items || []).filter(it => it.kind === "file").map(it => it.getAsFile()).filter(Boolean);
}
function bindSteerInput(ta, key, onFiles = () => {}) {
  if (!ta || ta.dataset.steerBound) return;
  ta.dataset.steerBound = "1";
  ta.addEventListener("paste", e => {
    const pastedFiles = clipboardFiles(e.clipboardData);
    if (pastedFiles.length) {
      e.preventDefault();
      addSteerFiles(key, pastedFiles).then(onFiles);
      return;
    }
    if (!steerLinks[key]) steerLinks[key] = [];
    if (interceptLinkPaste(e, steerLinks[key])) renderSteerAttachments(key);
    if (!steerLinks[key].length) delete steerLinks[key];
  });
}

function formatBytesShort(n) {
  if (!n) return "";
  if (n < 1024) return `${n} B`;
  if (n < 1048576) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1048576).toFixed(1)} MB`;
}

function hasExplicitDumpOwner(text = "") {
  if (selectedDumpOwner) return true;
  return getExplicitOwnerPrefixRe().test(String(text || "").trim());
}

function renderDumpAttachments() {
  const bar = document.getElementById("composerAttachBar");
  if (!bar) return;
  if (!dumpAttachments.length && !dumpLinks.length) {
    bar.innerHTML = "";
    bar.classList.remove("has-files");
    return;
  }
  bar.classList.add("has-files");
  const inp = document.getElementById("dumpInput");
  const needOwner = !hasExplicitDumpOwner(inp ? inp.value : "");
  const hintHtml = needOwner
    ? `<span class="att-owner-hint" id="attOwnerHint">Tap a team above to send</span>`
    : "";
  bar.innerHTML = attachmentChipsHtml(dumpAttachments) + (dumpLinks.length ? "" : hintHtml);
  bindAttachmentBar(bar, dumpAttachments, removeDumpAttachment);
  if (!dumpLinks.length) return;
  appendLinkChips(bar, dumpLinks, idx => {
    dumpLinks.splice(idx, 1);
    renderDumpAttachments();
    syncComposer();
  });
  if (needOwner) {
    const hint = document.createElement("span");
    hint.className = "att-owner-hint";
    hint.id = "attOwnerHint";
    hint.textContent = "Tap a team above to send";
    bar.appendChild(hint);
  }
}

/* Shared attachment strip for the Home dock and the card reply dock. An image is a 64px tile
   that opens the Lightbox (z 130, above even the expanded dock at 75) so it can be read while drafting; the draft and
   the dock state are never touched. Anything else stays a compact file pill. Previews are data: URLs, so there is no
   object URL to revoke. */
function attachmentChipsHtml(list) {
  return list.map((att, idx) => {
    const name = esc(att.name);
    const rm = `<button class="att-rm" type="button" aria-label="Remove ${name}" data-remove-file="${idx}">×</button>`;
    if (att.isImage && att.previewUrl) {
      return `<div class="att-thumb">
        <button class="att-thumb-open" type="button" aria-label="Preview ${name}" title="${name}" data-preview-file="${idx}"><img src="${esc(att.previewUrl)}" alt="" /></button>
        ${rm}
      </div>`;
    }
    return `<div class="att-doc" title="${name}">
      <span class="att-doc-name">${name}</span>
      <span class="att-doc-size">${esc((att.name.split(".").pop() || "file").toUpperCase())} · ${esc(formatBytesShort(att.size))}</span>
      ${rm}
    </div>`;
  }).join("");
}

function bindAttachmentBar(bar, list, onRemove) {
  bar.querySelectorAll("[data-remove-file]").forEach(btn => {
    btn.onclick = e => { e.stopPropagation(); onRemove(Number(btn.dataset.removeFile)); };
  });
  bar.querySelectorAll("[data-preview-file]").forEach(btn => {
    btn.onclick = e => { e.stopPropagation(); previewAttachment(list, Number(btn.dataset.previewFile), btn); };
  });
}

function previewAttachment(list, idx, opener) {
  const imgs = list.filter(a => a && a.isImage && a.previewUrl);
  const at = imgs.indexOf(list[idx]);
  if (at < 0 || typeof openLightboxUrls !== "function") return;
  openLightboxUrls(imgs.map(a => a.previewUrl), at, opener);
}

function removeDumpAttachment(idx) {
  dumpAttachments.splice(idx, 1);
  renderDumpAttachments();
  syncComposer();
}

function normalizeImageAttachmentName(rawName, enc) {
  const mimeMap = { "image/jpeg": ".jpg", "image/jpg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/heic": ".heic" };
  const mimeExt = mimeMap[String((enc && enc.mime) || "").toLowerCase()] || ".png";
  let name = (rawName || `pasted-${Date.now()}${enc.ext || mimeExt}`).trim();
  if (enc && enc.ext) {
    if (!name.toLowerCase().endsWith(enc.ext)) {
      name = name.replace(/\.[^.]+$/, "") + enc.ext;
    }
  } else if (!/\.(png|jpe?g|webp|heic)$/i.test(name)) {
    name = name.replace(/\.[^.]+$/, "") + mimeExt;
  }
  return name;
}

const DOC_MIME_EXT = Object.freeze(Object.assign(Object.create(null), {
  "application/pdf": ".pdf",
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
  "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
  "text/csv": ".csv",
  "application/csv": ".csv",
  "application/json": ".json",
  "text/markdown": ".md",
  "text/plain": ".txt",
}));

function docExtForMime(mime) {
  const key = String(mime || "").toLowerCase();
  return Object.prototype.hasOwnProperty.call(DOC_MIME_EXT, key) ? DOC_MIME_EXT[key] : "";
}

function normalizeTextAttachmentName(rawName, mime) {
  const ext = docExtForMime(mime) || ".md";
  let name = (rawName || `pasted-${Date.now()}${ext}`).trim();
  if (!/\.(md|markdown|txt|csv|json|pdf|docx|xlsx|pptx)$/i.test(name)) {
    name += ext;
  }
  return name;
}

async function encodeImageFile(file) {
  const dataUrl = await new Promise((resolve, reject) => {
    const fr = new FileReader();
    fr.onload = () => resolve(String(fr.result || ""));
    fr.onerror = () => reject(new Error("read failed"));
    fr.readAsDataURL(file);
  });
  // Downscale huge camera/screenshot PNGs cleanly on mobile so uploads stay crisp & fast
  if (file.size <= 450 * 1024 && /^image\/(png|jpeg|webp)$/i.test(file.type || "")) {
    const b64 = dataUrl.split(",")[1] || "";
    return { data_b64: b64, mime: file.type || "image/png", previewUrl: dataUrl, size: file.size, ext: null };
  }
  try {
    const img = await new Promise((resolve, reject) => {
      const im = new Image();
      im.onload = () => resolve(im);
      im.onerror = () => reject(new Error("decode failed"));
      im.src = dataUrl;
    });
    const renderJpeg = (maxSide, quality) => {
      let w = img.naturalWidth || img.width;
      let h = img.naturalHeight || img.height;
      if (w > maxSide || h > maxSide) {
        const scale = maxSide / Math.max(w, h);
        w = Math.round(w * scale);
        h = Math.round(h * scale);
      }
      const cv = document.createElement("canvas");
      cv.width = w; cv.height = h;
      cv.getContext("2d").drawImage(img, 0, 0, w, h);
      const outUrl = cv.toDataURL("image/jpeg", quality);
      const b64 = outUrl.split(",")[1] || "";
      return { data_b64: b64, mime: "image/jpeg", previewUrl: outUrl, size: Math.round(b64.length * 0.75), ext: ".jpg" };
    };
    let encoded = renderJpeg(2048, 0.86);
    if (encoded.size > 4.2 * 1024 * 1024) {
      encoded = renderJpeg(1440, 0.72);
    }
    return encoded;
  } catch (_) {
    const b64 = dataUrl.split(",")[1] || "";
    return { data_b64: b64, mime: file.type || "image/png", previewUrl: dataUrl, size: file.size, ext: null };
  }
}

const attachmentReads = new WeakMap();
// Files picked, pasted or dropped into any dock that are not in its draft yet: a read is queued behind the
// dock's earlier ones and a file joins the list only once it has been read. Counted here, before anything is
// awaited, so steerBusyReason() holds the page from the moment of the pick until the read has settled.
let attachmentReadsPending = 0;
function readDumpFiles(fileList, attachments) {
  const files = Array.from(fileList || []);
  attachmentReadsPending++;
  const pending = (attachmentReads.get(attachments) || Promise.resolve())
    .then(() => _readDumpFiles(files, attachments))
    .finally(() => { attachmentReadsPending--; });
  attachmentReads.set(attachments, pending.catch(() => {}));
  return pending;
}
async function _readDumpFiles(fileList, attachments) {
  const files = Array.from(fileList || []);
  let added = 0;
  for (const f of files) {
    if (attachments.length >= 4) { toast("Max 4 attachments per message"); break; }
    const rawName = (f.name || "").trim();
    let mime = (f.type || "").toLowerCase();
    const hasSuffix = rawName.includes(".");
    const isImg = /\.(png|jpe?g|webp|heic)$/i.test(rawName) || (!hasSuffix && /^(image\/(png|jpeg|webp|heic))$/.test(mime));
    let isFile = /\.(md|markdown|txt|csv|json|pdf|docx|xlsx|pptx)$/i.test(rawName) || (!hasSuffix && Boolean(docExtForMime(mime)));
    if (!isImg && !isFile && !hasSuffix && typeof f.slice === "function") {
      try {
        const head = new Uint8Array(await f.slice(0, 5).arrayBuffer());
        if (head.length === 5 && head[0] === 0x25 && head[1] === 0x50 && head[2] === 0x44 && head[3] === 0x46 && head[4] === 0x2d) {
          mime = "application/pdf";
          isFile = true;
        }
      } catch (_) {}
    }
    if (!isImg && !isFile) {
      toast("Use PNG, JPG, WebP, HEIC, MD, TXT, CSV, JSON, PDF, DOCX, XLSX or PPTX");
      continue;
    }
    if (f.size > 10 * 1024 * 1024) {
      toast(`${rawName || "File"} exceeds 10 MiB limit`);
      continue;
    }
    if (attachments.reduce((n, a) => n + a.size, 0) + f.size > 20 * 1024 * 1024) {
      toast("Attachments exceed 20 MiB total limit");
      continue;
    }
    try {
      if (isImg) {
        const enc = await encodeImageFile(f);
        if (enc.size > 10 * 1024 * 1024) {
          toast(`${rawName || "Image"} exceeds 10 MiB limit — try a smaller photo`, null, 4200);
          continue;
        }
        const name = normalizeImageAttachmentName(rawName, enc);
        attachments.push({ name, mime: enc.mime, data_b64: enc.data_b64, previewUrl: enc.previewUrl, size: enc.size, isImage: true });
      } else {
        const dataUrl = await new Promise((resolve, reject) => {
          const fr = new FileReader();
          fr.onload = () => resolve(String(fr.result || ""));
          fr.onerror = () => reject(new Error("read failed"));
          fr.readAsDataURL(f);
        });
        const b64 = dataUrl.split(",")[1] || "";
        const name = normalizeTextAttachmentName(rawName, mime);
        attachments.push({ name, mime: mime || "application/octet-stream", data_b64: b64, previewUrl: "", size: f.size, isImage: false });
      }
      added++;
    } catch (err) {
      toast("Could not attach file");
    }
  }
  return added;
}

let dumpFileReads = 0;
async function addDumpFiles(fileList) {
  dumpFileReads++;
  try {
    if (await readDumpFiles(fileList, dumpAttachments)) {
      triggerHaptic();
      renderDumpAttachments();
      syncComposer();
      document.getElementById("dumpInput").focus();
    }
  } finally {
    dumpFileReads--;
  }
}

let savedComposerScrollY = 0;

/* ---- Shared composer dock: one .composer-dock > .composer pill for the home Brain Dump dock (#composerDock, static
   markup in index.html) and any page dock rendered by composerPillHtml() (the Routine Inspector's steer box). Every
   dock gets the same 16px auto-growing textarea, expand-to-viewport mode and kb-open / --kb-offset lift, and is
   exempt from the inline scroll-above-keyboard helper (it is already pinned above the keyboard). ---- */
const COMPOSER_EXPAND_SVG = `<polyline points="15 3 21 3 21 9"/><polyline points="9 21 3 21 3 15"/><line x1="21" y1="3" x2="14" y2="10"/><line x1="3" y1="21" x2="10" y2="14"/>`;
const COMPOSER_COLLAPSE_SVG = `<polyline points="4 14 10 14 10 20"/><polyline points="20 10 14 10 14 4"/><line x1="14" y1="10" x2="21" y2="3"/><line x1="3" y1="21" x2="10" y2="14"/>`;

// `targets` / `attach` are trusted HTML (target chip, + button); `ctx` {label, removable} is the ↳ pill. Rest escaped here.
function composerPillHtml({ id, sendId, placeholder, label, sendLabel, targets = "", attach = "", ctx = null, max = 0, files = null }) {
  if (files) attach = `<input id="${esc(files.inputId)}" type="file" accept="image/*,.md,.markdown,.txt,.pdf,.docx,.xlsx,.pptx,.csv,.json,application/pdf,text/csv,application/json,text/markdown,text/plain" multiple hidden />
    <button class="attach-circle" type="button" data-composer-attach aria-label="Attach image or file" title="Attach image or file"><svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg></button>`;
  const x = ctx && ctx.removable ? `<button class="ctx-x" type="button" data-ctx-x aria-label="Close composer">×</button>` : "";
  const arrow = ctx && ctx.arrow === false ? "" : "↳ ";
  const pill = ctx ? `<span class="ctx-pill" tabindex="-1">${arrow}<span class="ctx-pill-label">${esc(ctx.label)}</span>${x}</span>` : "";
  return `<div class="composer">
      <div class="composer-top">
        <span class="composer-ctx">${targets}${pill}</span>
        <button class="expand-btn" type="button" data-composer-expand aria-label="Expand composer" title="Expand">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${COMPOSER_EXPAND_SVG}</svg>
          <span class="expand-lbl">Done</span>
        </button>
      </div>
      ${files ? `<div class="composer-attach-bar" id="${esc(files.barId)}"></div>` : ""}
      <div class="composer-row">${attach}
        <div class="composer-input-wrap"><textarea id="${esc(id)}" rows="1"${max ? ` maxlength="${Number(max)}"` : ""} aria-label="${esc(label)}" placeholder="${esc(placeholder)}"></textarea></div>
        <button class="send-circle" id="${esc(sendId)}" type="submit" aria-label="${esc(sendLabel)}">
          <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 19V5"/><path d="M5 12l7-7 7 7"/></svg>
        </button>
      </div>
    </div>`;
}

// Grow from one 34px row to at most ~42% of the visual viewport; the dock CSS trims it to fit.
function growComposerInput(ta, expanded) {
  if (!ta || !ta.style) return;
  if (expanded) { ta.style.height = ""; return; }
  const vh = (window.visualViewport && window.visualViewport.height) || window.innerHeight || 700;
  const maxH = Math.min(340, Math.max(84, Math.min(Math.round(vh * 0.42), vh - 170)));
  ta.style.height = "auto";
  ta.style.height = Math.min(maxH, Math.max(34, ta.scrollHeight || 0)) + "px";
}

function setComposerDockExpanded(dock, expanded) {
  if (!dock) return;
  dock.classList.toggle("is-expanded", expanded);
  const btn = dock.querySelector(".expand-btn");
  const icon = btn && btn.querySelector("svg");
  if (btn) btn.setAttribute("aria-label", expanded ? "Collapse composer" : "Expand composer");
  if (icon) icon.innerHTML = expanded ? COMPOSER_COLLAPSE_SVG : COMPOSER_EXPAND_SVG;
  if (!expanded) dock.style.removeProperty("--vv-top");
}

// Page docks (not the home dock, which syncComposer owns): grow, ready state, and the dock height the page's
// scroll area pads by so its last line can scroll clear of the pill.
function syncComposerDock(dock) {
  const ta = dock && dock.querySelector("textarea");
  if (!ta) return;
  const expanded = dock.classList.contains("is-expanded");
  growComposerInput(ta, expanded);
  const hasContent = ta.value.trim().length > 0 || Boolean(dock.querySelector(".composer-attach-bar.has-files"));
  const box = dock.querySelector(".composer");
  const send = dock.querySelector(".send-circle");
  if (box) box.classList.toggle("has-text", hasContent);
  if (send) send.classList.toggle("ready", hasContent);
  if (!expanded && dock.parentElement && dock.offsetHeight) dock.parentElement.style.setProperty("--dock-h", dock.offsetHeight + "px");
}

function toggleComposerDock(dock, forceVal = null) {
  const next = forceVal === null ? !dock.classList.contains("is-expanded") : Boolean(forceVal);
  if (next === dock.classList.contains("is-expanded")) return;
  const ta = dock.querySelector("textarea");
  setComposerDockExpanded(dock, next);
  triggerHaptic();
  syncComposerDock(dock);
  updateDockKeyboardOffset();
  if (next && ta) try { ta.focus({ preventScroll: true }); } catch (_) { ta.focus(); }
  scheduleDockKeyboardSync();
}

// Programmatic fill (a quick chip) or clear (after send); a clear also folds an expanded dock.
function setComposerText(ta, text) {
  if (!ta) return;
  ta.value = String(text || "");
  const dock = typeof ta.closest === "function" ? ta.closest(".composer-dock") : null;
  if (!dock) return;
  if (!ta.value) toggleComposerDock(dock, false);
  syncComposerDock(dock);
}

// Wire a rendered page dock. Touch keyboards keep Return = newline like the home dock; with a fine pointer and
// `enterSends`, Enter sends and Shift+Enter breaks the line. Cmd/Ctrl+Enter sends everywhere.
function initComposerDock(dock, { submit, enterSends = false } = {}) {
  if (!dock || dock.dataset.composerBound) return;
  dock.dataset.composerBound = "1";
  const ta = dock.querySelector("textarea");
  const box = dock.querySelector(".composer");
  const exp = dock.querySelector("[data-composer-expand]");
  if (!ta || !box) return;
  ta.addEventListener("input", () => syncComposerDock(dock));
  ta.addEventListener("focus", () => { box.classList.add("is-active"); scheduleDockKeyboardSync(); });
  ta.addEventListener("blur", () => { clearDockKeyboardTimers(); setTimeout(() => { if (!box.contains(document.activeElement)) box.classList.remove("is-active"); updateDockKeyboardOffset(); }, 120); });
  bindSubmitShortcut(ta, submit);
  ta.addEventListener("keydown", e => {
    if (e.key === "Escape" && dock.classList.contains("is-expanded") && !document.querySelector("#lightbox.open")) {
      e.preventDefault();
      e.stopPropagation();
      toggleComposerDock(dock, false);
    } else if (enterSends && e.key === "Enter" && !e.shiftKey && !e.metaKey && !e.ctrlKey && !e.isComposing
      && !(window.matchMedia && window.matchMedia("(pointer: coarse)").matches)) {
      e.preventDefault();
      submit();
    }
  });
  if (exp) {
    exp.addEventListener("mousedown", e => e.preventDefault());
    exp.addEventListener("click", () => toggleComposerDock(dock));
  }
  syncComposerDock(dock);
}

function toggleComposerExpand(forceVal = null) {
  const dock = document.getElementById("composerDock");
  const inp = document.getElementById("dumpInput");
  const nextExpanded = forceVal === null ? !composerExpanded : Boolean(forceVal);
  if (nextExpanded === composerExpanded) return;
  const prevDraft = inp ? inp.value : "";
  if (nextExpanded) {
    savedComposerScrollY = window.scrollY || document.documentElement.scrollTop || 0;
  }
  composerExpanded = nextExpanded;
  setComposerDockExpanded(dock, composerExpanded);
  document.documentElement.classList.toggle("composer-open", composerExpanded);
  document.body.style.overflow = composerExpanded ? "hidden" : "";
  // Guarantee draft text is preserved across expand/collapse transitions
  if (inp && inp.value !== prevDraft) inp.value = prevDraft;
  if (!composerExpanded) window.scrollTo(0, savedComposerScrollY);
  triggerHaptic();
  syncComposer();
  updateDockKeyboardOffset();
  if (composerExpanded && inp) {
    try { inp.focus({ preventScroll: true }); } catch (_) { inp.focus(); }
  }
  // Re-sync after iOS Safari finishes keyboard / visualViewport animation frames
  scheduleDockKeyboardSync();
}

function syncComposer({ saveDraft = true } = {}) {
  const inp = document.getElementById("dumpInput");
  const box = document.getElementById("composer");
  const btn = document.getElementById("dumpBtn");
  growComposerInput(inp, composerExpanded);
  const hasText = inp.value.trim().length > 0;
  const hasContent = hasText || dumpAttachments.length > 0 || dumpLinks.length > 0;
  box.classList.toggle("has-text", hasContent || Boolean(selectedDumpOwner));
  btn.classList.toggle("ready", hasContent);
  const qtags = document.getElementById("dumpQuickTags");
  if (qtags && hasExplicitDumpOwner(inp.value)) qtags.classList.remove("needs-owner");
  if (dumpAttachments.length || dumpLinks.length) renderDumpAttachments();
  inp.placeholder = selectedDumpOwner ? `Tell ${ownerName(selectedDumpOwner)}…` : "Brain dump or quick note…";
  // D441: a read-only open says why instead (state.js).
  const readOnly = typeof steerReadOnlyLabel === "function" && steerReadOnlyLabel();
  if (readOnly) inp.placeholder = readOnly;
  // The placeholder is not a label: the name follows the target.
  inp.setAttribute?.("aria-label", selectedDumpOwner ? `Message to ${ownerName(selectedDumpOwner)}` : "Brain dump or quick note");
  document.querySelectorAll(".qtag").forEach(b => {
    const on = b.dataset.owner === selectedDumpOwner;
    b.classList.toggle("selected", on);
    b.setAttribute?.("aria-pressed", on ? "true" : "false");
  });
  // A state refresh can arrive while another tab owns the latest draft.
  if (!saveDraft) return;
  // D441: until this open is confirmed the stored draft is not put back, so it is not this page's to write
  // over: an empty composer before that must never erase it (restoreDumpDraft).
  try { if (steerOpenConfirmed && typeof checkHomeDraft === "function") checkHomeDraft(inp.value); } catch (_) {}
  try { if (typeof steerOpenConfirmed === "undefined" || steerOpenConfirmed) localStorage.setItem(DRAFT_KEY, inp.value); } catch (_) {}
}

let _kbScrollTimers = [];
let _dockKbTimers = [];
let _dockKbRaf = 0;

function clearDockKeyboardTimers() {
  if (_dockKbRaf && typeof cancelAnimationFrame === "function") cancelAnimationFrame(_dockKbRaf);
  _dockKbRaf = 0;
  for (const t of _dockKbTimers) clearTimeout(t);
  _dockKbTimers = [];
}

function scheduleDockKeyboardSync() {
  clearDockKeyboardTimers();
  if (typeof requestAnimationFrame === "function") {
    _dockKbRaf = requestAnimationFrame(() => { _dockKbRaf = 0; updateDockKeyboardOffset(); });
  }
  for (const ms of [80, 220, 420]) _dockKbTimers.push(setTimeout(() => updateDockKeyboardOffset(), ms));
}

function _isEditableActive(el) {
  if (!el || el.nodeType !== 1) return false;
  if (el.isContentEditable || el.tagName === "TEXTAREA") return true;
  return el.tagName === "INPUT" && !["hidden", "checkbox", "radio", "file", "button", "submit"].includes(el.type);
}

function _isInlineEditable(el) {
  return _isEditableActive(el) && !el.isContentEditable && !el.closest(".composer-dock");
}

function ensureInputAboveKeyboard(el, { smooth = false } = {}) {
  if (!_isInlineEditable(el)) return;
  const target = el.closest(".fix-resend-confirm, .bd-downvote-sheet") || el;
  const vv = window.visualViewport;
  const vvTop = vv ? vv.offsetTop : 0;
  const vvHeight = vv ? vv.height : (window.innerHeight || 700);
  const visTop = vvTop + 58;
  const visBottom = vvTop + vvHeight - 16;
  const availH = Math.max(80, visBottom - visTop);
  const rect = target.getBoundingClientRect();
  if (!rect || (rect.width === 0 && rect.height === 0)) return;
  let delta = 0;
  if (rect.bottom > visBottom) {
    delta = rect.bottom - visBottom;
    // If the whole box is taller than the visible band above the keyboard, keep its top & focused input visible.
    if (rect.height > availH) {
      const inpRect = el.getBoundingClientRect();
      if (inpRect.bottom > visBottom) {
        delta = inpRect.bottom - visBottom;
      } else {
        delta = Math.min(delta, Math.max(0, rect.top - visTop));
      }
    }
  } else if (rect.top < visTop) {
    delta = rect.top - visTop;
  }
  if (Math.abs(delta) < 2) return;
  const scroller = el.closest("#detailScroll, .detail-scroll, .sys-scroll");
  if (scroller) {
    const nextTop = Math.max(0, scroller.scrollTop + delta);
    if (smooth && typeof scroller.scrollTo === "function") {
      scroller.scrollTo({ top: nextTop, behavior: "smooth" });
    } else {
      scroller.scrollTop = nextTop;
    }
  } else if (typeof window.scrollBy === "function") {
    window.scrollBy({ top: delta, behavior: smooth ? "smooth" : "auto" });
  }
}

function scheduleInputAboveKeyboard(el) {
  for (const t of _kbScrollTimers) clearTimeout(t);
  _kbScrollTimers = [];
  if (!_isInlineEditable(el)) return;
  requestAnimationFrame(() => {
    updateDockKeyboardOffset({ skipActiveScroll: true });
    ensureInputAboveKeyboard(el, { smooth: false });
  });
  for (const ms of [140, 340]) {
    _kbScrollTimers.push(setTimeout(() => {
      if (document.activeElement === el) {
        updateDockKeyboardOffset({ skipActiveScroll: true });
        ensureInputAboveKeyboard(el, { smooth: false });
      }
    }, ms));
  }
}

function updateDockKeyboardOffset(opts) {
  const vv = window.visualViewport;
  if (!vv) return;
  const innerH = window.innerHeight || 0;
  const root = document.documentElement;
  const layoutH = Math.max(innerH, (root && root.clientHeight) || 0);
  const vvTop = Math.max(0, Math.round(vv.offsetTop || 0));
  // >140px short (a chin is less), no focus, no zoom: a stale iOS reopen height, not a keyboard.
  const ghost = innerH - vv.height > 140 && (vv.scale || 1) <= 1.02 && !_isEditableActive(document.activeElement);
  const rawKb = Math.max(0, Math.round(innerH - vv.height - vv.offsetTop));
  const kbOpen = !ghost && (rawKb > 60 || Math.max(0, Math.round(layoutH - vv.height)) > 120);
  const vvHeight = Math.max(kbOpen ? 1 : 220, Math.round(vv.height || innerH || 700));
  const rootKb = kbOpen ? rawKb : 0;
  const visBottom = vvTop + vvHeight;
  if (root) {
    root.style.setProperty("--kb-offset", rootKb + "px");
    root.style.setProperty("--vv-top", vvTop + "px");
    root.style.setProperty("--vv-height", vvHeight + "px");
    root.style.setProperty("--sheet-max-height", (ghost ? innerH : vvHeight) + "px");
    root.style.setProperty("--vv-bottom", visBottom + "px");
    root.classList.toggle("kb-open", kbOpen);
    root.classList.toggle("kb-tight", kbOpen && vvHeight < 340);
  }
  for (const dock of document.querySelectorAll(".composer-dock")) {
    const sheet = typeof dock.closest === "function" ? dock.closest(".detail-page.open") : null;
    let dockKb = rootKb;
    let sheetPinned = false;
    if (sheet) {
      if (kbOpen && typeof sheet.getBoundingClientRect === "function") {
        const rect = sheet.getBoundingClientRect();
        if (rect && rect.height > 0) {
          dockKb = Math.max(0, Math.round(rect.bottom - visBottom));
          sheetPinned = Math.abs(rect.top - vvTop) <= 2 && Math.abs(rect.bottom - visBottom) <= 2;
        }
      } else if (!kbOpen) dockKb = 0;
      if (sheet.style) {
        if (kbOpen) sheet.style.setProperty("--kb-offset", dockKb + "px");
        else sheet.style.removeProperty("--kb-offset");
      }
    }
    dock.style.setProperty("--kb-offset", dockKb + "px");
    dock.classList.toggle("kb-open", kbOpen);
    if (dock.classList.contains("is-expanded")) dock.style.setProperty("--vv-top", (sheet && sheetPinned ? 0 : vvTop) + "px");
    // Restoring or resizing this page must never save its stale Home input.
    if (dock.id === "composerDock") growComposerInput(document.getElementById("dumpInput"), composerExpanded);
    else syncComposerDock(dock);
  }
  if (!(opts && opts.skipActiveScroll) && kbOpen && _isInlineEditable(document.activeElement)) ensureInputAboveKeyboard(document.activeElement, { smooth: false });
}

if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
  document.addEventListener("visibilitychange", () => document.visibilityState === "visible" ? scheduleViewportSync() : cancelViewportSync());
  document.addEventListener("focusin", ev => {
    const t = ev && ev.target;
    if (t && typeof t.closest === "function" && t.closest(".composer-dock")) scheduleDockKeyboardSync();
  });
  document.addEventListener("focusout", ev => {
    const t = ev && ev.target;
    if (t && typeof t.closest === "function" && t.closest(".composer-dock")) clearDockKeyboardTimers();
  });
  document.addEventListener("input", ev => {
    const t = ev && ev.target;
    const r = document.documentElement;
    if (r && r.classList && r.classList.contains("kb-open") && t && typeof t.closest === "function" && t.closest(".composer-dock")) {
      scheduleDockKeyboardSync();
    }
  });
}
// An iOS reopen fires only visibilitychange; re-measure until it settles.
let _vvSync = [], _vvRaf = 0;
function cancelViewportSync() {
  if (_vvRaf && typeof cancelAnimationFrame === "function") cancelAnimationFrame(_vvRaf);
  for (const t of _vvSync) clearTimeout(t);
  _vvSync = []; _vvRaf = 0;
}
function scheduleViewportSync() {
  cancelViewportSync();
  const run = () => updateDockKeyboardOffset({ skipActiveScroll: true });
  run();
  if (typeof requestAnimationFrame === "function") _vvRaf = requestAnimationFrame(() => { _vvRaf = 0; run(); });
  for (const ms of [120, 360]) _vvSync.push(setTimeout(run, ms));
}
if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
  for (const ev of ["pageshow", "focus", "resize", "orientationchange"]) window.addEventListener(ev, scheduleViewportSync);
  window.addEventListener("scroll", () => {
    const r = document.documentElement;
    if (r && r.classList && r.classList.contains("kb-open")) updateDockKeyboardOffset({ skipActiveScroll: true });
  }, { passive: true });
}

// Shared file/link wiring for a page composer; keep binary drafts in memory.
function bindComposerAttachments(dock, source) {
  const getDraft = typeof source === "function" ? source : () => source;
  const ta = dock.querySelector("textarea");
  const box = dock.querySelector(".composer");
  const bar = dock.querySelector(".composer-attach-bar");
  const input = dock.querySelector('input[type="file"]');
  const render = () => {
    const cur = getDraft() || { attachments: [], links: [] };
    bar.classList.toggle("has-files", Boolean(cur.attachments.length || cur.links.length));
    bar.innerHTML = attachmentChipsHtml(cur.attachments);
    bindAttachmentBar(bar, cur.attachments, idx => { cur.attachments.splice(idx, 1); render(); });
    appendLinkChips(bar, cur.links, idx => { cur.links.splice(idx, 1); render(); });
    syncComposerDock(dock);
  };
  const add = files => {
    const target = getDraft();
    if (!target) return Promise.resolve();
    target.reading = (target.reading || 0) + 1;
    target.reads = (target.reads || 0) + 1; // reads ever started here (D502: a bound Send's tap counts them)
    target.pending = readDumpFiles(files, target.attachments).then(added => {
      if (added && dock.isConnected && getDraft() === target) { triggerHaptic(); render(); }
    }).finally(() => { target.reading--; });
    return target.pending;
  };
  dock.querySelector("[data-composer-attach]").addEventListener("click", () => input.click());
  input.addEventListener("change", () => { add(input.files); input.value = ""; });
  ta.addEventListener("paste", e => {
    const files = clipboardFiles(e.clipboardData);
    const cur = getDraft();
    if (files.length) { e.preventDefault(); add(files); }
    else if (cur && interceptLinkPaste(e, cur.links)) render();
  });
  box.addEventListener("dragover", e => { e.preventDefault(); box.classList.add("drag-over"); });
  box.addEventListener("dragleave", e => { if (!box.contains(e.relatedTarget)) box.classList.remove("drag-over"); });
  box.addEventListener("drop", e => {
    e.preventDefault();
    box.classList.remove("drag-over");
    add(e.dataTransfer?.files);
  });
  render();
  return render;
}
