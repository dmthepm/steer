// Queue-Zero Mix (Balance / News / Photos weighted roll), Settings Mix row + dial sheet,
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
const _toast = m => { if (typeof toast === "function") toast(m); };
const _$ = id => (typeof document !== "undefined" ? document.getElementById(id) : null);
const _EXT = 'target="_blank" rel="noopener noreferrer"';
const _CARD_IGN = "a,button,details,summary,.quiet-strip,.empty-actions";
const _MIX_CLS = { balance: "is-bal", news: "is-news", photos: "is-photos" };
const _postJson = (url, body) => fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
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
  let hasPort = false, rawPort = "";
  if (auth.startsWith("[")) {
    const endBr = auth.indexOf("]");
    if (endBr < 2) return "";
    const rest = auth.slice(endBr + 1);
    if (rest) { if (!rest.startsWith(":")) return ""; hasPort = true; rawPort = rest.slice(1); }
  } else if (auth.includes(":")) {
    hasPort = true; rawPort = auth.slice(auth.indexOf(":") + 1);
  }
  if (hasPort && (!/^[0-9]{1,5}$/.test(rawPort) || +rawPort < 1 || +rawPort > 65535)) return "";
  try {
    const u = new URL(s);
    if ((u.protocol !== "http:" && u.protocol !== "https:") || !u.hostname || u.username || u.password) return "";
    if (u.port && (!/^[0-9]{1,5}$/.test(u.port) || +u.port < 1 || +u.port > 65535)) return "";
    return u.href;
  } catch (_) { return ""; }
}
const safeFeedHttpUrl = safeFeedUrl;

function cleanMixObj(raw) {
  const def = { balance: 100, news: 0, photos: 0 };
  if (!raw || typeof raw !== "object") return def;
  const b = Number(raw.balance), n = Number(raw.news), p = Number(raw.photos);
  return (!Number.isInteger(b) || !Number.isInteger(n) || !Number.isInteger(p) || b < 0 || n < 0 || p < 0 || b + n + p !== 100)
    ? def : { balance: b, news: n, photos: p };
}

function ingestQueueZeroMix(mix, items) {
  if (mix && typeof mix === "object") queueZeroMix = cleanMixObj(mix);
  if (!Array.isArray(items)) return;
  feedItems = items.filter(it => it && typeof it.id === "string" && it.id && typeof it.title === "string");
  for (const it of feedItems) {
    if (it.vote === "down") feedSuppressed.add(it.id);
    if (it.vote === "up" || it.vote === "down") feedLocalVotes.set(it.id, it.vote);
  }
}

function normalizeMixWeights(prev, key, rawVal) {
  const cur = cleanMixObj(prev);
  if (!MIX_KEYS.includes(key)) return cur;
  const val = Math.max(0, Math.min(100, Math.round(Number(rawVal) || 0)));
  const [k0, k1] = MIX_KEYS.filter(k => k !== key);
  const rem = 100 - val, sum = cur[k0] + cur[k1];
  let o0 = 0, o1 = 0;
  if (rem > 0) {
    if (sum > 0) { o0 = Math.max(0, Math.min(rem, Math.round((cur[k0] / sum) * rem))); o1 = rem - o0; }
    else if (k0 === "balance" || k1 !== "balance") o0 = rem;
    else o1 = rem;
  }
  return { ...cur, [key]: val, [k0]: o0, [k1]: o1 };
}

function visibleFeedItems(kind) {
  return feedItems.filter(it => it.kind === kind && !feedSuppressed.has(it.id) && it.vote !== "down" && feedLocalVotes.get(it.id) !== "down");
}

function rollQueueZeroSlot(mix, pools, randFn) {
  const m = cleanMixObj(mix), has = k => Array.isArray(pools && pools[k]) && pools[k].length > 0;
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
  if (!pool.length) { if (currentFeedItem && currentFeedItem.kind === kind) currentFeedItem = null; return null; }
  const curId = currentFeedItem && currentFeedItem.kind === kind ? currentFeedItem.id : null;
  if (!forceNew && curId) {
    const still = pool.find(it => it.id === curId);
    if (still) return (currentFeedItem = still);
  }
  const notCur = it => pool.length === 1 || it.id !== curId;
  let avail = pool.filter(it => !it.seen && !feedSessionSeen.has(it.id) && notCur(it));
  if (!avail.length) avail = pool.filter(it => !feedSessionSeen.has(it.id) && notCur(it));
  if (!avail.length) { pool.forEach(it => feedSessionSeen.delete(it.id)); avail = pool.filter(notCur); }
  const chosen = avail[0] || pool[0];
  feedSessionSeen.add(chosen.id);
  return (currentFeedItem = chosen);
}

const _mixSumHtml = m => `<strong class="qz-v-bal">${m.balance}%</strong> Balance · <strong class="qz-v-news">${m.news}%</strong> News · <strong class="qz-v-photos">${m.photos}%</strong> Photos`;
const _mixBarHtml = m => MIX_KEYS.map(k => `<span class="qz-seg ${_MIX_CLS[k]}" style="width:${m[k]}%"></span>`).join("");

function renderSettingsMixSectionHtml() {
  const m = cleanMixObj(queueZeroMix);
  return `<section class="set-sec" id="setMixSec"><div class="set-sec-h"><span>Queue-Zero</span></div>`
    + `<button class="set-row set-mix-btn" id="setMixRow" type="button" onclick="openMixSheet()" aria-haspopup="dialog" aria-label="Adjust Queue-Zero Mix">`
    + `<span class="set-row-main"><span class="set-row-title">Queue-Zero Mix</span>`
    + `<span class="set-row-sub set-mix-sub" id="setMixSummary">${_mixSumHtml(m)}</span></span>`
    + `<span class="set-mix-chev" aria-hidden="true">›</span></button>`
    + `<div class="qz-mix-bar set-mix-bar" id="setMixBar" aria-hidden="true">${_mixBarHtml(m)}</div></section>`;
}

function syncSettingsMixRow() {
  const m = cleanMixObj(queueZeroMix), sum = _$("setMixSummary"), bar = _$("setMixBar");
  if (sum) sum.innerHTML = _mixSumHtml(m);
  if (bar) bar.innerHTML = _mixBarHtml(m);
}

function _formatFeedAge(ts) {
  if (!ts) return "";
  if (typeof relAge === "function") return relAge(ts);
  const ms = Date.now() - Date.parse(ts);
  if (!Number.isFinite(ms) || ms < 0) return "";
  const m = Math.floor(ms / 60000), h = Math.floor(m / 60);
  return m < 60 ? `${Math.max(1, m)}m ago` : (h < 48 ? `${h}h ago` : `${Math.floor(h / 24)}d ago`);
}

function _feedVoteBtnsHtml(idAttr, curVote, clsPrefix) {
  return [["up", "More like this", FEED_THUMB_UP_SVG], ["down", "Less like this", FEED_THUMB_DOWN_SVG]].map(([v, lbl, svg]) =>
    `<button class="empty-act ${clsPrefix}-${v}${curVote === v ? " is-voted" : ""}" type="button" data-feed-id="${idAttr}" data-vote="${v}" aria-label="${lbl}" title="${lbl}" onclick="event.stopPropagation();feedVote(this.dataset.feedId,this.dataset.vote,this)">${svg}</button>`
  ).join("");
}

function _feedMeta(item) {
  const age = _formatFeedAge(item.published_at);
  const readMin = Math.max(1, Math.min(120, Number(item.read_min) || 3));
  return {
    age, readMin, safeUrl: safeFeedUrl(item.url), idAttr: esc(item.id),
    curVote: feedLocalVotes.get(item.id) || item.vote || "",
    meta: [item.source, age, `${readMin} min read`].filter(Boolean).join(" · "),
  };
}

function _feedIgn(ev, card) { const t = ev && ev.target; return !!(t && t !== card && typeof t.closest === "function" && t.closest(_CARD_IGN)); }
function _openCardEl(el) { const id = (el && el.dataset && el.dataset.feedId) || (el && typeof el.getAttribute === "function" && el.getAttribute("data-feed-id")) || ""; if (id) openReaderSheet(id); }
function onNewsCardClick(ev, card) { if (!_feedIgn(ev, card)) _openCardEl(card); }
function onNewsCardKeydown(ev, card) { if (ev && (ev.key === "Enter" || ev.key === " ") && !_feedIgn(ev, card)) { if (typeof ev.preventDefault === "function") ev.preventDefault(); _openCardEl(card); } }

function renderNewsQueueZeroHtml(item, entering = false) {
  const { age, readMin, safeUrl, idAttr, curVote, meta } = _feedMeta(item);
  const kicker = ["NEWS", age ? age.toUpperCase() : "", `${readMin} MIN READ`].filter(Boolean).join(" · ");
  const extBtn = safeUrl
    ? `<a class="qz-ext-btn" href="${esc(safeUrl)}" ${_EXT} aria-label="Open original article" title="Open original article" onclick="event.stopPropagation()">↗</a>`
    : "";
  return `<div class="empty qz-news-card${entering ? " is-entering" : ""}" data-feed-id="${idAttr}" data-feed-kind="news" role="button" tabindex="0" aria-label="Read article: ${esc(item.title)}" onclick="onNewsCardClick(event,this)" onkeydown="onNewsCardKeydown(event,this)">`
    + `<div class="empty-head"><div class="empty-kicker qz-kicker"><span class="qz-sq is-news" aria-hidden="true"></span>${esc(kicker)}</div>`
    + `<div class="empty-actions">${_feedVoteBtnsHtml(idAttr, curVote, "empty")}</div></div>`
    + `<h2 class="qz-news-title">${esc(item.title)}</h2><div class="qz-news-meta">${esc(meta)}</div>`
    + (item.teaser ? `<p class="qz-news-teaser">${esc(item.teaser)}</p>` : "")
    + `<div class="qz-news-foot"><span class="qz-read-cue">Tap to read <span class="qz-read-chev" aria-hidden="true">›</span></span>${extBtn}</div>`
    + `${typeof renderQuietPulseStrip === "function" ? renderQuietPulseStrip() : ""}</div>`;
}

function maybeRenderMixFeedCard(forceNew = false, entering = false) {
  const deck = _$("deck"); if (!deck) return false;
  const pools = { balance: typeof visibleFamilyNotes === "function" ? visibleFamilyNotes() : [], news: visibleFeedItems("news"), photos: visibleFeedItems("photos") };
  let slot = currentQueueZeroKind;
  if (forceNew || !currentFeedItem || slot !== "news" || !pools.news.some(it => it.id === currentFeedItem.id)) slot = rollQueueZeroSlot(queueZeroMix, pools);
  currentQueueZeroKind = slot;
  if (slot !== "news") { currentFeedItem = null; return false; }
  const item = pickNextFeedItem("news", forceNew);
  if (!item) { currentQueueZeroKind = "balance"; return false; }
  deck.innerHTML = renderNewsQueueZeroHtml(item, entering);
  return true;
}

async function postFeedVote(body) {
  try { const res = await _postJson("/api/feed-vote", body); return res && res.ok ? "ok" : "failed"; }
  catch (_) { return "failed"; }
}

async function feedVote(itemId, vote, btn) {
  const item = feedItems.find(it => it.id === itemId);
  if (!item || (vote !== "up" && vote !== "down")) return;
  _haptic(); feedLocalVotes.set(itemId, vote); item.seen = true; item.vote = vote;
  if (vote === "down") feedSuppressed.add(itemId);
  if (btn && btn.classList) btn.classList.add("is-voted");
  if (readerItemId === itemId) _refreshReaderVoteButtons(itemId);
  else if (!feedAdvancing) { feedAdvancing = itemId; setTimeout(() => { feedAdvancing = null; _rerenderQZero(); }, 260); }
  const res = await postFeedVote({ item_id: itemId, kind: item.kind, vote });
  _toast(res === "ok" ? (vote === "up" ? "Saved — more like this" : "Hidden — feedback saved") : "Couldn't save that vote");
}

function _refreshReaderVoteButtons(itemId) {
  const page = _$("readerPage"); if (!page) return;
  const v = feedLocalVotes.get(itemId) || "";
  for (const k of ["up", "down"]) { const b = page.querySelector(`.rdr-${k}`); if (b && b.classList) b.classList.toggle("is-voted", v === k); }
}

function renderMixSheetBody() {
  const body = _$("mixSheetBody"); if (!body || !mixDraft) return;
  const rowsHtml = MIX_KEYS.map(k => {
    const val = mixDraft[k], cls = _MIX_CLS[k], lbl = MIX_LABELS[k];
    return `<div class="mix-row" data-mix-key="${k}"><div class="mix-row-head"><span class="mix-row-label">${lbl}</span>`
      + `<div class="mix-row-ctrl"><button class="mix-step" type="button" aria-label="Decrease ${lbl}" onclick="stepMixWeight('${k}',-5)"${val <= 0 ? " disabled" : ""}>−</button>`
      + `<span class="mix-row-pct ${cls}">${val}%</span>`
      + `<button class="mix-step" type="button" aria-label="Increase ${lbl}" onclick="stepMixWeight('${k}',5)"${val >= 100 ? " disabled" : ""}>+</button></div></div>`
      + `<div class="mix-row-bar" aria-hidden="true"><span class="mix-row-fill ${cls}" style="width:${val}%"></span></div>`
      + `<input class="mix-slider ${cls}" type="range" min="0" max="100" step="5" value="${val}" aria-label="${lbl} percentage" oninput="onMixSliderInput('${k}',this.value)"></div>`;
  }).join("");
  const hint = (mixDraft.news > 0 && !visibleFeedItems("news").length)
    ? "No articles in your reading stash yet — Balance fills in automatically until curated stories arrive."
    : "Weights roll on every Queue-Zero view and fall back to Balance whenever a pool is empty.";
  body.innerHTML = `<div class="mix-rows">${rowsHtml}</div><p class="mix-hint">${hint}</p><div class="mix-actions"><button class="bal-btn" type="button" onclick="closeMixSheet()">Cancel</button><button class="mix-save-btn" id="mixSaveBtn" type="button" onclick="saveQueueZeroMix()"${mixSaving ? " disabled" : ""}>${mixSaving ? "Saving…" : "Save mix"}</button></div>`;
}

function openMixSheet() {
  const sheet = _$("mixSheet"); if (!sheet) return;
  _haptic(); mixDraft = cleanMixObj(queueZeroMix); renderMixSheetBody();
  sheet.hidden = false; sheet.setAttribute("aria-hidden", "false"); _syncOv();
  const panel = _$("mixSheetPanel"); if (panel && typeof panel.focus === "function") panel.focus();
}
function closeMixSheet() {
  const sheet = _$("mixSheet"); if (!sheet) return;
  sheet.hidden = true; sheet.setAttribute("aria-hidden", "true"); mixDraft = null; _syncOv();
  const row = _$("setMixRow"); if (row && typeof row.focus === "function") row.focus();
}
function onMixSliderInput(key, val) { mixDraft = normalizeMixWeights(mixDraft || queueZeroMix, key, val); renderMixSheetBody(); }
function stepMixWeight(key, delta) { _haptic(); const b = mixDraft || cleanMixObj(queueZeroMix); mixDraft = normalizeMixWeights(b, key, b[key] + delta); renderMixSheetBody(); }

async function saveQueueZeroMix() {
  if (!mixDraft || mixSaving) return;
  const next = cleanMixObj(mixDraft); mixSaving = true; renderMixSheetBody();
  try {
    const res = await _postJson("/api/mix", next);
    if (!res || !res.ok) throw new Error("save failed");
    const data = await res.json().catch(() => null);
    queueZeroMix = cleanMixObj((data && data.mix) || next);
    syncSettingsMixRow(); closeMixSheet(); _rerenderQZero();
    _toast(`Mix saved · ${queueZeroMix.balance}% Balance · ${queueZeroMix.news}% News`);
  } catch (_) { _toast("Couldn't save mix"); }
  finally { mixSaving = false; if (mixDraft) renderMixSheetBody(); }
}

/* ---- Strict HTML-escaped Clean Reader Sheet ---- */

function _renderEmphasisPlain(raw) {
  const s = String(raw || ""); let out = "", i = 0;
  while (i < s.length) {
    if (s[i] === "*" && s[i + 1] === "*") {
      const e = s.indexOf("**", i + 2);
      if (e > i + 2 && !s.slice(i + 2, e).includes("\n")) { out += `<strong>${esc(s.slice(i + 2, e))}</strong>`; i = e + 2; continue; }
    }
    if (s[i] === "*" && s[i + 1] !== "*") {
      const e = s.indexOf("*", i + 1);
      if (e > i + 1 && s[e + 1] !== "*" && !s.slice(i + 1, e).includes("\n")) { out += `<em>${esc(s.slice(i + 1, e))}</em>`; i = e + 1; continue; }
    }
    out += esc(s[i++]);
  }
  return out;
}

function _inlineReaderMd(raw) {
  const src = String(raw || ""); let out = "", plain = "", i = 0;
  const flush = () => { if (plain) { out += _renderEmphasisPlain(plain); plain = ""; } };
  while (i < src.length) {
    const ch = src[i];
    if (ch === "`") {
      const e = src.indexOf("`", i + 1);
      if (e > i + 1 && e - i - 1 <= 200 && !src.slice(i + 1, e).includes("\n")) { flush(); out += `<code class="rdr-code">${esc(src.slice(i + 1, e))}</code>`; i = e + 1; continue; }
    }
    if (ch === "[") {
      const cb = src.indexOf("]", i + 1);
      if (cb > i + 1 && cb - i - 1 <= 120 && src[cb + 1] === "(") {
        const lbl = src.slice(i + 1, cb), cp = src.indexOf(")", cb + 2);
        if (!lbl.includes("\n") && !lbl.includes("[") && cp > cb + 2 && cp - cb - 2 <= 2048) {
          const href = src.slice(cb + 2, cp);
          if (!/[\s\n]/.test(href)) {
            flush(); const safe = safeFeedUrl(href);
            out += safe ? `<a class="rdr-link" href="${esc(safe)}" ${_EXT}>${_renderEmphasisPlain(lbl)}</a>` : `${_renderEmphasisPlain(lbl)} (${esc(href)})`;
            i = cp + 1; continue;
          }
        }
      }
    }
    plain += ch; i += 1;
  }
  flush(); return out;
}

function renderReaderMarkdown(rawMd) {
  const text = String(rawMd || "").replace(/\r\n?/g, "\n").trim(); if (!text) return "";
  const out = []; let para = [], listType = "", listItems = [], quoteLines = [], inCode = false, codeLines = [];
  const flushPara = () => { if (para.length) { out.push(`<p class="rdr-p">${_inlineReaderMd(para.join(" "))}</p>`); para = []; } };
  const flushList = () => { if (!listItems.length) return; const t = listType === "ol" ? "ol" : "ul"; out.push(`<${t} class="rdr-list${t === "ol" ? " is-ol" : ""}">${listItems.join("")}</${t}>`); listItems = []; listType = ""; };
  const flushQuote = () => { if (quoteLines.length) { out.push(`<blockquote class="rdr-quote"><p>${_inlineReaderMd(quoteLines.join(" "))}</p></blockquote>`); quoteLines = []; } };
  const flushAll = () => { flushPara(); flushList(); flushQuote(); };
  for (const rawLine of text.split("\n")) {
    const t = rawLine.trim();
    if (t.startsWith("```")) { flushAll(); if (inCode) { out.push(`<pre class="rdr-pre"><code>${esc(codeLines.join("\n"))}</code></pre>`); codeLines = []; inCode = false; } else inCode = true; continue; }
    if (inCode) { codeLines.push(rawLine); continue; }
    if (!t) { flushAll(); continue; }
    let m;
    if ((m = t.match(/^(#{1,3})\s+(.+)$/))) { flushAll(); const g = m[1].length === 3 ? "h3" : "h2"; out.push(`<${g} class="rdr-h${m[1].length}">${_inlineReaderMd(m[2])}</${g}>`); continue; }
    if ((m = t.match(/^>[ \t]?(.*)$/))) { flushPara(); flushList(); quoteLines.push(m[1].trim()); continue; }
    flushQuote();
    if ((m = t.match(/^[-*•]\s+(.+)$/))) { flushPara(); if (listType && listType !== "ul") flushList(); listType = "ul"; listItems.push(`<li>${_inlineReaderMd(m[1])}</li>`); continue; }
    if ((m = t.match(/^\d+\.\s+(.+)$/))) { flushPara(); if (listType && listType !== "ol") flushList(); listType = "ol"; listItems.push(`<li>${_inlineReaderMd(m[1])}</li>`); continue; }
    flushList(); para.push(t);
  }
  flushAll();
  if (codeLines.length) out.push(`<pre class="rdr-pre"><code>${esc(codeLines.join("\n"))}</code></pre>`);
  return out.join("");
}

function resetReaderSheetState(page = _$("readerPage")) {
  if (!page) return;
  if (typeof page._edgeSwipeReset === "function") page._edgeSwipeReset();
  if (page.classList) page.classList.remove("dragging");
  if (page.style) { page.style.transform = ""; page.style.transition = ""; }
}

function openReaderSheet(itemId) {
  const item = feedItems.find(it => it.id === itemId), page = _$("readerPage");
  if (!item || !page) return;
  _haptic(); resetReaderSheetState(page); readerItemId = item.id; feedSessionSeen.add(item.id);
  if (!item.seen) { item.seen = true; postFeedVote({ item_id: item.id, kind: item.kind, vote: "seen" }); }
  const { readMin, safeUrl, idAttr, curVote, meta } = _feedMeta(item);
  const bodyHtml = renderReaderMarkdown(item.body_md) || (item.teaser ? `<p class="rdr-p">${esc(item.teaser)}</p>` : '<p class="rdr-p">No clean article text saved for this item.</p>');
  page.innerHTML = `<div class="detail-nav rdr-nav"><button class="nav-back" type="button" onclick="closeReaderSheet()"><svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="15 18 9 12 15 6"/></svg>Back</button><div class="rdr-nav-mid">READER · ${readMin}M</div><div class="rdr-nav-right"><button class="rdr-aa-btn" type="button" onclick="cycleReaderSize()" aria-label="Change reading text size" title="Text size">Aa</button>${safeUrl ? `<a class="rdr-orig-link" href="${esc(safeUrl)}" ${_EXT}>Original ↗</a>` : ""}</div></div><div class="detail-scroll rdr-scroll" id="readerScroll"><article class="rdr-inner" data-size="${esc(readerSize)}"><h1 class="rdr-title">${esc(item.title)}</h1>${meta ? `<div class="rdr-byline">${esc(meta)}</div>` : ""}<div class="rdr-body">${bodyHtml}</div><div class="rdr-foot"><div class="rdr-foot-votes">${_feedVoteBtnsHtml(idAttr, curVote, "rdr")}</div>${safeUrl ? `<a class="rdr-foot-orig" href="${esc(safeUrl)}" ${_EXT}>Open original ↗</a>` : ""}</div></article></div>`;
  page.setAttribute("aria-hidden", "false"); page.classList.add("open"); _syncOv();
}

function closeReaderSheet() {
  const page = _$("readerPage"); if (!page) return;
  resetReaderSheetState(page); page.classList.remove("open"); page.setAttribute("aria-hidden", "true"); readerItemId = null; _syncOv();
}
function cycleReaderSize() {
  readerSize = READER_SIZES[(READER_SIZES.indexOf(readerSize) + 1) % READER_SIZES.length];
  try { localStorage.setItem(READER_SIZE_KEY, readerSize); } catch (_) {}
  const inner = document.querySelector("#readerPage .rdr-inner"); if (inner) inner.setAttribute("data-size", readerSize);
  _haptic();
}
if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
  document.addEventListener("keydown", ev => {
    if (ev.key !== "Escape") return;
    const rd = _$("readerPage"); if (rd && rd.classList.contains("open")) { ev.preventDefault(); closeReaderSheet(); return; }
    const ms = _$("mixSheet"); if (ms && !ms.hidden) { ev.preventDefault(); closeMixSheet(); }
  });
  document.addEventListener("visibilitychange", () => resetReaderSheetState());
}
if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
  ["pageshow", "blur"].forEach(ev => window.addEventListener(ev, () => resetReaderSheetState()));
}
const _rdEl = _$("readerPage");
if (_rdEl) {
  if (typeof bindEdgeSwipeBack === "function") bindEdgeSwipeBack(_rdEl, closeReaderSheet);
  if (typeof _rdEl.addEventListener === "function") _rdEl.addEventListener("touchcancel", () => resetReaderSheetState(_rdEl), { passive: true });
}
