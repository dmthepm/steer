// Queue-Zero Mix (Balance / News / Photos weighted roll), 44px Mix strip + dial sheet,
// and strict HTML-escaped in-app Clean Reader sheet.

const READER_SIZE_KEY = "steer_reader_size_v1";
const READER_SIZES = ["sm", "md", "lg"];
const MIX_KEYS = ["balance", "news", "photos"];
const MIX_LABELS = { balance: "Balance", news: "News", photos: "Photos" };
const _svg16 = d => `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${d}</svg>`;
const FEED_THUMB_UP_SVG = _svg16('<path d="M7 10v12"/><path d="M15 5.88 14 10h5.83a2 2 0 0 1 1.92 2.56l-2.33 8A2 2 0 0 1 17.5 22H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.76a2 2 0 0 0 1.79-1.11L12 2a3.13 3.13 0 0 1 3 3.88Z"/>');
const FEED_THUMB_DOWN_SVG = _svg16('<path d="M17 14V2"/><path d="M9 18.12 10 14H4.17a2 2 0 0 1-1.92-2.56l2.33-8A2 2 0 0 1 6.5 2H20a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.76a2 2 0 0 0-1.79 1.11L12 22a3.13 3.13 0 0 1-3-3.88Z"/>');
const _haptic = () => { if (typeof triggerHaptic === "function") triggerHaptic(); };
const _syncOv = () => { if (typeof _syncBodyOverflow === "function") _syncBodyOverflow(); };
const _rerenderQZero = () => { if (typeof isFamilyCardShown === "function" && isFamilyCardShown() && typeof renderEmptyFamilyCard === "function") renderEmptyFamilyCard(true, true); };

let queueZeroMix = { balance: 100, news: 0, photos: 0 };
let feedItems = [];
const feedSuppressed = new Set();
const feedSessionSeen = new Set();
const feedLocalVotes = new Map();
let currentFeedItem = null;
let currentQueueZeroKind = "balance";
let feedAdvancing = null;
let mixDraft = null;
let mixSaving = false;
let readerItemId = null;
let readerSize = "md";

try {
  const savedSz = localStorage.getItem(READER_SIZE_KEY);
  if (READER_SIZES.includes(savedSz)) readerSize = savedSz;
} catch (_) {}

function safeFeedUrl(raw) {
  if (typeof raw !== "string") return "";
  const s = raw.trim();
  if (!s || s.length > 2048 || !/^https?:\/\//i.test(s) || /[\u0000-\u001f\u007f-\u009f\u2028\u2029\s\\]|%5c/i.test(s)) return "";
  const auth = s.slice(s.indexOf("://") + 3).split(/[/?#]/, 1)[0];
  if (!auth || auth.includes("@")) return "";
  let rawPort = "";
  if (auth.startsWith("[")) {
    const endBr = auth.indexOf("]");
    if (endBr < 2) return "";
    const rest = auth.slice(endBr + 1);
    if (rest) { if (!rest.startsWith(":")) return ""; rawPort = rest.slice(1); }
  } else if (auth.includes(":")) {
    rawPort = auth.slice(auth.indexOf(":") + 1);
  }
  if ((auth.includes(":") && !auth.startsWith("[")) || (auth.startsWith("[") && auth.slice(auth.indexOf("]") + 1))) {
    if (!/^[0-9]{1,5}$/.test(rawPort) || +rawPort < 1 || +rawPort > 65535) return "";
  }
  try {
    const u = new URL(s);
    if ((u.protocol !== "http:" && u.protocol !== "https:") || !u.hostname || u.username || u.password) return "";
    if (u.port && (!/^[0-9]{1,5}$/.test(u.port) || +u.port < 1 || +u.port > 65535)) return "";
    return u.href;
  } catch (_) { return ""; }
}
function safeFeedHttpUrl(raw) { return safeFeedUrl(raw); }

function cleanMixObj(raw) {
  if (!raw || typeof raw !== "object") return { balance: 100, news: 0, photos: 0 };
  const b = Number(raw.balance), n = Number(raw.news), p = Number(raw.photos);
  if (!Number.isInteger(b) || !Number.isInteger(n) || !Number.isInteger(p) || b < 0 || n < 0 || p < 0 || b + n + p !== 100) {
    return { balance: 100, news: 0, photos: 0 };
  }
  return { balance: b, news: n, photos: p };
}

function ingestQueueZeroMix(mix, items) {
  if (mix && typeof mix === "object") queueZeroMix = cleanMixObj(mix);
  if (Array.isArray(items)) {
    feedItems = items.filter(it => it && typeof it.id === "string" && it.id && typeof it.title === "string");
    for (const it of feedItems) {
      if (it.vote === "down") feedSuppressed.add(it.id);
      if (it.vote === "up" || it.vote === "down") feedLocalVotes.set(it.id, it.vote);
    }
  }
}

function normalizeMixWeights(prev, changedKey, rawVal) {
  const cur = cleanMixObj(prev);
  if (!MIX_KEYS.includes(changedKey)) return cur;
  const val = Math.max(0, Math.min(100, Math.round(Number(rawVal) || 0)));
  const others = MIX_KEYS.filter(k => k !== changedKey);
  const rem = 100 - val;
  const prevOtherSum = cur[others[0]] + cur[others[1]];
  let o0 = 0, o1 = 0;
  if (rem > 0) {
    if (prevOtherSum > 0) {
      o0 = Math.max(0, Math.min(rem, Math.round((cur[others[0]] / prevOtherSum) * rem)));
      o1 = rem - o0;
    } else if (others[0] === "balance" || !others.includes("balance")) {
      o0 = rem;
    } else {
      o1 = rem;
    }
  }
  return { ...cur, [changedKey]: val, [others[0]]: o0, [others[1]]: o1 };
}

function visibleFeedItems(kind) {
  return feedItems.filter(it => it.kind === kind && !feedSuppressed.has(it.id) && it.vote !== "down" && feedLocalVotes.get(it.id) !== "down");
}

function rollQueueZeroSlot(mix, pools, randFn) {
  const m = cleanMixObj(mix);
  const has = k => Array.isArray(pools && pools[k]) && pools[k].length > 0;
  const r = (typeof randFn === "function" ? randFn() : Math.random()) * 100;
  const rolled = r < m.balance ? "balance" : (r < m.balance + m.news ? "news" : "photos");
  if (has(rolled)) return rolled;
  if (has("balance")) return "balance";
  for (const k of ["news", "photos"]) if (m[k] > 0 && has(k)) return k;
  for (const k of ["news", "photos"]) if (has(k)) return k;
  return "balance";
}

function pickNextFeedItem(kind, forceNew = false) {
  const pool = visibleFeedItems(kind);
  if (!pool.length) {
    if (currentFeedItem && currentFeedItem.kind === kind) currentFeedItem = null;
    return null;
  }
  const curId = currentFeedItem && currentFeedItem.kind === kind ? currentFeedItem.id : null;
  if (!forceNew && curId) {
    const still = pool.find(it => it.id === curId);
    if (still) { currentFeedItem = still; return still; }
  }
  const notCur = it => pool.length === 1 || it.id !== curId;
  let avail = pool.filter(it => !it.seen && !feedSessionSeen.has(it.id) && notCur(it));
  if (!avail.length) avail = pool.filter(it => !feedSessionSeen.has(it.id) && notCur(it));
  if (!avail.length) {
    for (const it of pool) feedSessionSeen.delete(it.id);
    avail = pool.filter(notCur);
  }
  const chosen = avail[0] || pool[0];
  feedSessionSeen.add(chosen.id);
  currentFeedItem = chosen;
  return chosen;
}

function shouldShowMixStrip() {
  return feedItems.length > 0 || queueZeroMix.news > 0 || queueZeroMix.photos > 0;
}

function queueZeroMixStripHtml() {
  if (!shouldShowMixStrip()) return "";
  const m = cleanMixObj(queueZeroMix);
  return `<button class="qz-mix-strip" id="qzMixStrip" type="button" onclick="openMixSheet()" aria-haspopup="dialog" aria-label="Adjust Queue-Zero Mix">`
    + `<span class="qz-mix-row"><span class="qz-mix-kicker">MIX</span>`
    + `<span class="qz-mix-vals"><strong class="qz-v-bal">${m.balance}%</strong> Balance <span class="dot" aria-hidden="true">·</span> <strong class="qz-v-news">${m.news}%</strong> News <span class="dot" aria-hidden="true">·</span> <strong class="qz-v-photos">${m.photos}%</strong> Photos</span>`
    + `<span class="qz-mix-chev" aria-hidden="true">›</span></span>`
    + `<span class="qz-mix-bar" aria-hidden="true"><span class="qz-seg is-bal" style="width:${m.balance}%"></span><span class="qz-seg is-news" style="width:${m.news}%"></span><span class="qz-seg is-photos" style="width:${m.photos}%"></span></span>`
    + `</button>`;
}

function _formatFeedAge(ts) {
  if (!ts) return "";
  if (typeof relAge === "function") return relAge(ts);
  const ms = Date.now() - Date.parse(ts);
  if (!Number.isFinite(ms) || ms < 0) return "";
  const mins = Math.floor(ms / 60000);
  if (mins < 60) return `${Math.max(1, mins)}m ago`;
  const hrs = Math.floor(mins / 60);
  return hrs < 48 ? `${hrs}h ago` : `${Math.floor(hrs / 24)}d ago`;
}

function _feedVoteBtnsHtml(idAttr, curVote, clsPrefix) {
  return `<button class="empty-act ${clsPrefix}-up${curVote === "up" ? " is-voted" : ""}" type="button" aria-label="More like this" title="More like this" onclick="feedVote('${idAttr}','up',this)">${FEED_THUMB_UP_SVG}</button>`
    + `<button class="empty-act ${clsPrefix}-down${curVote === "down" ? " is-voted" : ""}" type="button" aria-label="Less like this" title="Less like this" onclick="feedVote('${idAttr}','down',this)">${FEED_THUMB_DOWN_SVG}</button>`;
}

function renderNewsQueueZeroHtml(item, entering = false) {
  const age = _formatFeedAge(item.published_at);
  const readMin = Math.max(1, Math.min(120, Number(item.read_min) || 3));
  const kicker = ["NEWS", age ? age.toUpperCase() : "", `${readMin} MIN READ`].filter(Boolean).join(" · ");
  const meta = [item.source, age, `${readMin} min read`].filter(Boolean).join(" · ");
  const safeUrl = safeFeedHttpUrl(item.url);
  const curVote = feedLocalVotes.get(item.id) || item.vote || "";
  const idAttr = esc(item.id);
  const extBtn = safeUrl
    ? `<a class="qz-ext-btn" href="${esc(safeUrl)}" target="_blank" rel="noopener noreferrer" aria-label="Open original article" title="Open original article">↗</a>`
    : "";
  return `${queueZeroMixStripHtml()}<div class="empty qz-news-card${entering ? " is-entering" : ""}" data-feed-id="${idAttr}" data-feed-kind="news">`
    + `<div class="empty-head"><div class="empty-kicker qz-kicker"><span class="qz-sq is-news" aria-hidden="true"></span>${esc(kicker)}</div>`
    + `<div class="empty-actions">${_feedVoteBtnsHtml(idAttr, curVote, "empty")}</div></div>`
    + `<h2 class="qz-news-title">${esc(item.title)}</h2>`
    + `<div class="qz-news-meta">${esc(meta)}</div>`
    + (item.teaser ? `<p class="qz-news-teaser">${esc(item.teaser)}</p>` : "")
    + `<div class="qz-news-actions"><button class="qz-read-btn" type="button" onclick="openReaderSheet('${idAttr}')">Read clean article</button>${extBtn}</div>`
    + `${typeof renderQuietPulseStrip === "function" ? renderQuietPulseStrip() : ""}</div>`;
}

function maybeRenderMixFeedCard(forceNew = false, entering = false) {
  const deck = document.getElementById("deck");
  if (!deck) return false;
  const pools = {
    balance: typeof visibleFamilyNotes === "function" ? visibleFamilyNotes() : [],
    news: visibleFeedItems("news"),
    photos: visibleFeedItems("photos"),
  };
  let slot = currentQueueZeroKind;
  if (forceNew || !currentFeedItem || slot !== "news" || !pools.news.some(it => it.id === currentFeedItem.id)) {
    slot = rollQueueZeroSlot(queueZeroMix, pools);
  }
  currentQueueZeroKind = slot;
  if (slot !== "news") {
    currentFeedItem = null;
    return false;
  }
  const item = pickNextFeedItem("news", forceNew);
  if (!item) {
    currentQueueZeroKind = "balance";
    return false;
  }
  deck.innerHTML = renderNewsQueueZeroHtml(item, entering);
  return true;
}

async function postFeedVote(body) {
  try {
    const res = await fetch("/api/feed-vote", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    return res && res.ok ? "ok" : "failed";
  } catch (_) { return "failed"; }
}

async function feedVote(itemId, vote, btn) {
  const item = feedItems.find(it => it.id === itemId);
  if (!item || (vote !== "up" && vote !== "down")) return;
  _haptic();
  feedLocalVotes.set(itemId, vote);
  item.seen = true;
  item.vote = vote;
  if (vote === "down") feedSuppressed.add(itemId);
  if (btn && btn.classList) btn.classList.add("is-voted");

  if (readerItemId === itemId) {
    _refreshReaderVoteButtons(itemId);
  } else if (!feedAdvancing) {
    feedAdvancing = itemId;
    setTimeout(() => { feedAdvancing = null; _rerenderQZero(); }, 260);
  }
  const res = await postFeedVote({ item_id: itemId, kind: item.kind, vote });
  if (typeof toast === "function") toast(res === "ok" ? (vote === "up" ? "Saved — more like this" : "Hidden — feedback saved") : "Couldn't save that vote");
}

function _refreshReaderVoteButtons(itemId) {
  const page = document.getElementById("readerPage");
  if (!page) return;
  const v = feedLocalVotes.get(itemId) || "";
  const up = page.querySelector(".rdr-up"), dn = page.querySelector(".rdr-down");
  if (up && up.classList) up.classList.toggle("is-voted", v === "up");
  if (dn && dn.classList) dn.classList.toggle("is-voted", v === "down");
}

function renderMixSheetBody() {
  const body = document.getElementById("mixSheetBody");
  if (!body || !mixDraft) return;
  const rowsHtml = MIX_KEYS.map(k => {
    const val = mixDraft[k];
    const fillCls = k === "news" ? "is-news" : (k === "balance" ? "is-bal" : "is-photos");
    return `<div class="mix-row" data-mix-key="${k}"><div class="mix-row-head"><span class="mix-row-label">${MIX_LABELS[k]}</span>`
      + `<div class="mix-row-ctrl"><button class="mix-step" type="button" aria-label="Decrease ${MIX_LABELS[k]}" onclick="stepMixWeight('${k}',-5)"${val <= 0 ? " disabled" : ""}>−</button>`
      + `<span class="mix-row-pct ${fillCls}">${val}%</span>`
      + `<button class="mix-step" type="button" aria-label="Increase ${MIX_LABELS[k]}" onclick="stepMixWeight('${k}',5)"${val >= 100 ? " disabled" : ""}>+</button></div></div>`
      + `<div class="mix-row-bar" aria-hidden="true"><span class="mix-row-fill ${fillCls}" style="width:${val}%"></span></div>`
      + `<input class="mix-slider ${fillCls}" type="range" min="0" max="100" step="5" value="${val}" aria-label="${MIX_LABELS[k]} percentage" oninput="onMixSliderInput('${k}',this.value)"></div>`;
  }).join("");
  const hint = (mixDraft.news > 0 && visibleFeedItems("news").length === 0)
    ? "No articles in your reading stash yet — Balance fills in automatically until curated stories arrive."
    : "Weights roll on every Queue-Zero view and fall back to Balance whenever a pool is empty.";
  body.innerHTML = `<div class="mix-rows">${rowsHtml}</div><p class="mix-hint">${hint}</p>`
    + `<div class="mix-actions"><button class="bal-btn" type="button" onclick="closeMixSheet()">Cancel</button>`
    + `<button class="mix-save-btn" id="mixSaveBtn" type="button" onclick="saveQueueZeroMix()"${mixSaving ? " disabled" : ""}>${mixSaving ? "Saving…" : "Save mix"}</button></div>`;
}

function openMixSheet() {
  const sheet = document.getElementById("mixSheet");
  if (!sheet) return;
  _haptic();
  mixDraft = cleanMixObj(queueZeroMix);
  renderMixSheetBody();
  sheet.hidden = false;
  sheet.setAttribute("aria-hidden", "false");
  _syncOv();
  const panel = document.getElementById("mixSheetPanel");
  if (panel && typeof panel.focus === "function") panel.focus();
}

function closeMixSheet() {
  const sheet = document.getElementById("mixSheet");
  if (!sheet) return;
  sheet.hidden = true;
  sheet.setAttribute("aria-hidden", "true");
  mixDraft = null;
  _syncOv();
}

function onMixSliderInput(key, val) {
  mixDraft = normalizeMixWeights(mixDraft || queueZeroMix, key, val);
  renderMixSheetBody();
}

function stepMixWeight(key, delta) {
  _haptic();
  const base = mixDraft || cleanMixObj(queueZeroMix);
  mixDraft = normalizeMixWeights(base, key, base[key] + delta);
  renderMixSheetBody();
}

async function saveQueueZeroMix() {
  if (!mixDraft || mixSaving) return;
  const next = cleanMixObj(mixDraft);
  mixSaving = true;
  renderMixSheetBody();
  try {
    const res = await fetch("/api/mix", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(next) });
    if (!res || !res.ok) throw new Error("save failed");
    const data = await res.json().catch(() => null);
    queueZeroMix = cleanMixObj((data && data.mix) || next);
    closeMixSheet();
    _rerenderQZero();
    if (typeof toast === "function") toast(`Mix saved · ${queueZeroMix.balance}% Balance · ${queueZeroMix.news}% News`);
  } catch (_) {
    if (typeof toast === "function") toast("Couldn't save mix");
  } finally {
    mixSaving = false;
    if (mixDraft) renderMixSheetBody();
  }
}

/* ---- Strict HTML-escaped Clean Reader Sheet ---- */

function _renderEmphasisPlain(raw) {
  const s = String(raw || "");
  let out = "", i = 0;
  while (i < s.length) {
    if (s[i] === "*" && s[i + 1] === "*") {
      const end = s.indexOf("**", i + 2);
      if (end > i + 2 && !s.slice(i + 2, end).includes("\n")) { out += `<strong>${esc(s.slice(i + 2, end))}</strong>`; i = end + 2; continue; }
    }
    if (s[i] === "*" && s[i + 1] !== "*") {
      const end = s.indexOf("*", i + 1);
      if (end > i + 1 && s[end + 1] !== "*" && !s.slice(i + 1, end).includes("\n")) { out += `<em>${esc(s.slice(i + 1, end))}</em>`; i = end + 1; continue; }
    }
    out += esc(s[i++]);
  }
  return out;
}

function _inlineReaderMd(raw) {
  const src = String(raw || "");
  let out = "", plain = "", i = 0;
  const flush = () => { if (plain) { out += _renderEmphasisPlain(plain); plain = ""; } };
  while (i < src.length) {
    const ch = src[i];
    if (ch === "`") {
      const end = src.indexOf("`", i + 1);
      if (end > i + 1 && end - i - 1 <= 200 && !src.slice(i + 1, end).includes("\n")) {
        flush(); out += `<code class="rdr-code">${esc(src.slice(i + 1, end))}</code>`; i = end + 1; continue;
      }
    }
    if (ch === "[") {
      const cb = src.indexOf("]", i + 1);
      if (cb > i + 1 && cb - i - 1 <= 120 && src[cb + 1] === "(") {
        const lbl = src.slice(i + 1, cb), cp = src.indexOf(")", cb + 2);
        if (!lbl.includes("\n") && !lbl.includes("[") && cp > cb + 2 && cp - cb - 2 <= 2048) {
          const href = src.slice(cb + 2, cp);
          if (!/[\s\n]/.test(href)) {
            flush();
            const safe = safeFeedUrl(href);
            out += safe ? `<a class="rdr-link" href="${esc(safe)}" target="_blank" rel="noopener noreferrer">${_renderEmphasisPlain(lbl)}</a>` : `${_renderEmphasisPlain(lbl)} (${esc(href)})`;
            i = cp + 1; continue;
          }
        }
      }
    }
    plain += ch; i += 1;
  }
  flush();
  return out;
}

function renderReaderMarkdown(rawMd) {
  const text = String(rawMd || "").replace(/\r\n?/g, "\n").trim();
  if (!text) return "";
  const out = [];
  let para = [], listType = "", listItems = [], quoteLines = [], inCode = false, codeLines = [];
  const flushPara = () => { if (para.length) { out.push(`<p class="rdr-p">${_inlineReaderMd(para.join(" "))}</p>`); para = []; } };
  const flushList = () => {
    if (!listItems.length) return;
    const tag = listType === "ol" ? "ol" : "ul";
    out.push(`<${tag} class="rdr-list${tag === "ol" ? " is-ol" : ""}">${listItems.join("")}</${tag}>`);
    listItems = []; listType = "";
  };
  const flushQuote = () => { if (quoteLines.length) { out.push(`<blockquote class="rdr-quote"><p>${_inlineReaderMd(quoteLines.join(" "))}</p></blockquote>`); quoteLines = []; } };

  for (const rawLine of text.split("\n")) {
    const t = rawLine.trim();
    if (t.startsWith("```")) {
      flushPara(); flushList(); flushQuote();
      if (inCode) { out.push(`<pre class="rdr-pre"><code>${esc(codeLines.join("\n"))}</code></pre>`); codeLines = []; inCode = false; }
      else inCode = true;
      continue;
    }
    if (inCode) { codeLines.push(rawLine); continue; }
    if (!t) { flushPara(); flushList(); flushQuote(); continue; }
    const hMatch = t.match(/^(#{1,3})\s+(.+)$/);
    if (hMatch) {
      flushPara(); flushList(); flushQuote();
      const tag = hMatch[1].length === 3 ? "h3" : "h2";
      out.push(`<${tag} class="rdr-h${hMatch[1].length}">${_inlineReaderMd(hMatch[2])}</${tag}>`);
      continue;
    }
    const qMatch = t.match(/^>[ \t]?(.*)$/);
    if (qMatch) { flushPara(); flushList(); quoteLines.push(qMatch[1].trim()); continue; }
    flushQuote();
    const ulMatch = t.match(/^[-*•]\s+(.+)$/);
    if (ulMatch) { flushPara(); if (listType && listType !== "ul") flushList(); listType = "ul"; listItems.push(`<li>${_inlineReaderMd(ulMatch[1])}</li>`); continue; }
    const olMatch = t.match(/^\d+\.\s+(.+)$/);
    if (olMatch) { flushPara(); if (listType && listType !== "ol") flushList(); listType = "ol"; listItems.push(`<li>${_inlineReaderMd(olMatch[1])}</li>`); continue; }
    flushList();
    para.push(t);
  }
  flushPara(); flushList(); flushQuote();
  if (codeLines.length) out.push(`<pre class="rdr-pre"><code>${esc(codeLines.join("\n"))}</code></pre>`);
  return out.join("");
}

function openReaderSheet(itemId) {
  const item = feedItems.find(it => it.id === itemId);
  const page = document.getElementById("readerPage");
  if (!item || !page) return;
  if (typeof triggerHaptic === "function") triggerHaptic();
  readerItemId = item.id;
  feedSessionSeen.add(item.id);
  if (!item.seen) {
    item.seen = true;
    postFeedVote({ item_id: item.id, kind: item.kind, vote: "seen" });
  }
  const age = _formatFeedAge(item.published_at);
  const readMin = Math.max(1, Math.min(120, Number(item.read_min) || 3));
  const safeUrl = safeFeedHttpUrl(item.url);
  const byline = [item.source, age, `${readMin} min read`].filter(Boolean).join(" · ");
  const bodyHtml = renderReaderMarkdown(item.body_md)
    || (item.teaser ? `<p class="rdr-p">${esc(item.teaser)}</p>` : '<p class="rdr-p">No clean article text saved for this item.</p>');
  const curVote = feedLocalVotes.get(item.id) || item.vote || "";
  const idAttr = esc(item.id);
  page.innerHTML = `<div class="detail-nav rdr-nav">`
    + `<button class="nav-back" type="button" onclick="closeReaderSheet()"><svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="15 18 9 12 15 6"/></svg>Back</button>`
    + `<div class="rdr-nav-mid">READER · ${readMin}M</div>`
    + `<div class="rdr-nav-right"><button class="rdr-aa-btn" type="button" onclick="cycleReaderSize()" aria-label="Change reading text size" title="Text size">Aa</button>`
    + (safeUrl ? `<a class="rdr-orig-link" href="${esc(safeUrl)}" target="_blank" rel="noopener noreferrer">Original ↗</a>` : "")
    + `</div></div><div class="detail-scroll rdr-scroll" id="readerScroll"><article class="rdr-inner" data-size="${esc(readerSize)}">`
    + `<h1 class="rdr-title">${esc(item.title)}</h1>`
    + (byline ? `<div class="rdr-byline">${esc(byline)}</div>` : "")
    + `<div class="rdr-body">${bodyHtml}</div>`
    + `<div class="rdr-foot"><div class="rdr-foot-votes">${_feedVoteBtnsHtml(idAttr, curVote, "rdr")}</div>`
    + (safeUrl ? `<a class="rdr-foot-orig" href="${esc(safeUrl)}" target="_blank" rel="noopener noreferrer">Open original ↗</a>` : "")
    + `</div></article></div>`;
  page.setAttribute("aria-hidden", "false");
  page.classList.add("open");
  if (typeof _syncBodyOverflow === "function") _syncBodyOverflow();
}

function closeReaderSheet() {
  const page = document.getElementById("readerPage");
  if (!page) return;
  page.classList.remove("open");
  page.setAttribute("aria-hidden", "true");
  readerItemId = null;
  if (typeof _syncBodyOverflow === "function") _syncBodyOverflow();
}

function cycleReaderSize() {
  readerSize = READER_SIZES[(READER_SIZES.indexOf(readerSize) + 1) % READER_SIZES.length];
  try { localStorage.setItem(READER_SIZE_KEY, readerSize); } catch (_) {}
  const inner = document.querySelector("#readerPage .rdr-inner");
  if (inner) inner.setAttribute("data-size", readerSize);
  if (typeof triggerHaptic === "function") triggerHaptic();
}

if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
  document.addEventListener("keydown", ev => {
    if (ev.key !== "Escape") return;
    const rd = document.getElementById("readerPage");
    if (rd && rd.classList.contains("open")) { ev.preventDefault(); closeReaderSheet(); return; }
    const ms = document.getElementById("mixSheet");
    if (ms && !ms.hidden) { ev.preventDefault(); closeMixSheet(); }
  });
}

if (typeof bindEdgeSwipeBack === "function" && typeof document !== "undefined") {
  const _rdEl = document.getElementById("readerPage");
  if (_rdEl) bindEdgeSwipeBack(_rdEl, closeReaderSheet);
}
