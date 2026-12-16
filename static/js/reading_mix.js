// Empty-deck mix (Balance / News / Photos weighted roll), Settings Mix row + dial sheet,
// and strict HTML-escaped in-app Clean Reader sheet.

const READER_SIZE_KEY = "steer_reader_size_v1";
const READER_SIZES = ["sm", "md", "lg"];
const MIX_KEYS = ["balance", "news", "photos"];
const MIX_LABELS = { balance: "Balance", news: "Reading", photos: "Photos" };
const _svg16 = d => `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${d}</svg>`;
const FEED_THUMB_UP_SVG = _svg16('<path d="M7 10v12"/><path d="M15 5.88 14 10h5.83a2 2 0 0 1 1.92 2.56l-2.33 8A2 2 0 0 1 17.5 22H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.76a2 2 0 0 0 1.79-1.11L12 2a3.13 3.13 0 0 1 3 3.88Z"/>');
const FEED_THUMB_DOWN_SVG = _svg16('<path d="M17 14V2"/><path d="M9 18.12 10 14H4.17a2 2 0 0 1-1.92-2.56l2.33-8A2 2 0 0 1 6.5 2H20a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.76a2 2 0 0 0-1.79 1.11L12 22a3.13 3.13 0 0 1-3-3.88Z"/>');
const _haptic = () => { if (typeof triggerHaptic === "function") triggerHaptic(); };
const _syncOv = () => { if (typeof _syncBodyOverflow === "function") _syncBodyOverflow(); };
const _toast = m => { if (typeof toast === "function") toast(m); };
const _$ = id => (typeof document !== "undefined" ? document.getElementById(id) : null);
const _EXT = 'target="_blank" rel="noopener noreferrer"';
const _CARD_IGN = "a,button,input,form,details,summary,.quiet-strip,.empty-actions,.feed-feedback";
const _MIX_CLS = { balance: "is-bal", news: "is-news", photos: "is-photos" };
const _postJson = (url, body) => fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const _rerenderQZero = () => { if (typeof isFamilyCardShown === "function" && isFamilyCardShown() && typeof renderEmptyFamilyCard === "function") renderEmptyFamilyCard(true, true); };

let queueZeroMix = { balance: 100, news: 0, photos: 0 };
let feedItems = [];
const feedSessionSeen = new Set();
const feedLocalVotes = new Map();
const feedVotePending = new Set();
const feedMuted = new Set();
let currentFeedItem = null;
let lastFeedItemId = "";
try { lastFeedItemId = localStorage.getItem("steer_feed_last_v1") || ""; } catch (_) {}
let currentQueueZeroKind = "balance";
let queueZeroSlotChosen = false;
let mixDraft = null;
let mixSaving = false;
let readerItemId = null;
let readerSize = "md";

try {
  const savedSz = localStorage.getItem(READER_SIZE_KEY);
  if (READER_SIZES.includes(savedSz)) readerSize = savedSz;
} catch (_) {}

// Feed and reader links pass the one shared http(s) check (no userinfo, backslashes or bad ports).
function safeFeedUrl(raw) { return window.SteerCore.safeHttpUrl(raw); }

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
    if (!feedVotePending.has(it.id) && feedLocalVotes.get(it.id) === (it.vote || "")) {
      feedLocalVotes.delete(it.id);
    }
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
  return feedItems.filter(it => it.kind === kind && !feedMuted.has(it.id) && _currentFeedVote(it) !== "down");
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
  const curId = currentFeedItem && currentFeedItem.kind === kind ? currentFeedItem.id : lastFeedItemId;
  if (!forceNew && currentFeedItem) {
    const still = pool.find(it => it.id === curId);
    if (still) return (currentFeedItem = still);
  }
  const notCur = it => pool.length === 1 || it.id !== curId;
  let avail = pool.filter(it => !it.seen && !feedSessionSeen.has(it.id) && notCur(it));
  if (!avail.length) avail = pool.filter(it => !feedSessionSeen.has(it.id) && notCur(it));
  if (!avail.length) { pool.forEach(it => feedSessionSeen.delete(it.id)); avail = pool.filter(notCur); }
  const chosen = avail[0] || pool[0];
  feedSessionSeen.add(chosen.id);
  lastFeedItemId = chosen.id;
  try { localStorage.setItem("steer_feed_last_v1", chosen.id); } catch (_) {}
  return (currentFeedItem = chosen);
}

const _mixSumHtml = m => `<strong class="qz-v-bal">${m.balance}%</strong> Balance · <strong class="qz-v-news">${m.news}%</strong> Reading · <strong class="qz-v-photos">${m.photos}%</strong> Photos`;
const _mixBarHtml = m => MIX_KEYS.map(k => `<span class="qz-seg ${_MIX_CLS[k]}" style="width:${m[k]}%"></span>`).join("");

function renderSettingsMixSectionHtml() {
  const m = cleanMixObj(queueZeroMix);
  return `<section class="set-sec" id="setMixSec"><div class="set-sec-h"><span>When caught up</span></div>`
    + `<button class="set-row set-mix-btn" id="setMixRow" type="button" onclick="openMixSheet()" aria-haspopup="dialog" aria-label="Adjust Empty-deck mix">`
    + `<span class="set-row-main"><span class="set-row-title">Empty-deck mix</span>`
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

function _currentFeedVote(item) {
  return feedLocalVotes.get(item.id) ?? item.vote ?? "";
}

function _feedVoteBtnsHtml(idAttr, curVote, clsPrefix) {
  return [["up", "Like article", FEED_THUMB_UP_SVG], ["down", "Less like this", FEED_THUMB_DOWN_SVG]].map(([v, label, svg]) =>
    `<button class="empty-act feed-vote ${clsPrefix}-${v}${curVote === v ? " is-voted" : ""}" type="button" data-feed-id="${idAttr}" data-vote="${v}" aria-label="${label}" aria-pressed="${curVote === v}"${feedVotePending.has(idAttr) ? " disabled" : ""} onclick="event.stopPropagation();feedVote(this.dataset.feedId,this.dataset.vote,this)">${svg}${v === "up" ? '<span class="feed-liked">Liked</span>' : ""}</button>`
  ).join("");
}

function _feedMeta(item) {
  const age = _formatFeedAge(item.published_at);
  const readMin = Math.max(1, Math.min(120, Number(item.read_min) || 3));
  return {
    age, readMin, safeUrl: safeFeedUrl(item.url), idAttr: esc(item.id),
    curVote: _currentFeedVote(item),
    meta: [item.source || "Reading", age, `${readMin} min read`].filter(Boolean).join(" · "),
  };
}

function _feedIgn(ev, card) { const t = ev && ev.target; return !!(t && t !== card && typeof t.closest === "function" && t.closest(_CARD_IGN)); }
function _openCardEl(el) { const id = (el && el.dataset && el.dataset.feedId) || (el && typeof el.getAttribute === "function" && el.getAttribute("data-feed-id")) || ""; if (id) openReaderSheet(id); }
function onNewsCardClick(ev, card) { if (!_feedIgn(ev, card)) _openCardEl(card); }

function renderNewsQueueZeroHtml(item, entering = false) {
  const { age, readMin, idAttr, curVote, meta } = _feedMeta(item);
  const kicker = [feedProvenance(item), age.replace(/ ago$/, ""), `${readMin} min`]
    .filter(Boolean).join(" · ").toUpperCase();
  return `<div class="empty qz-news-card${entering ? " is-entering" : ""}" data-feed-id="${idAttr}" data-feed-kind="news" onclick="onNewsCardClick(event,this)">`
    + `<div class="empty-head"><div class="empty-kicker qz-kicker"><span class="qz-sq is-news" aria-hidden="true"></span><span class="qz-kicker-text" title="${esc(kicker)}">${esc(kicker)}</span></div>`
    + `<div class="empty-actions">${_feedVoteBtnsHtml(idAttr, curVote, "empty")}</div></div>`
    + `<h2 class="qz-news-title">${esc(item.title)}</h2><div class="qz-news-meta">${esc(meta)}</div>`
    + (item.teaser ? `<p class="qz-news-teaser">${esc(item.teaser)}</p>` : "")
    + `<div class="qz-news-foot"><button class="qz-read-cue" type="button" data-feed-id="${idAttr}" onclick="_openCardEl(this)">Read ›</button></div>`
    + `${typeof renderQuietPulseStrip === "function" ? renderQuietPulseStrip() : ""}</div>`;
}

function maybeRenderMixFeedCard(forceNew = false, entering = false, readingNext = false) {
  const deck = _$("deck"); if (!deck) return false;
  const card = deck.querySelector(".qz-news-card");
  if (!forceNew && (deck.querySelector(".feed-feedback") || feedVotePending.has(card?.dataset.feedId))) return true;
  const photos = typeof visibleMixPhotos === "function" ? visibleMixPhotos() : [];
  const pools = { balance: typeof visibleFamilyNotes === "function" ? visibleFamilyNotes() : [], news: visibleFeedItems("news"), photos };
  let slot = currentQueueZeroKind;
  if (readingNext && pools.news.length) slot = "news";
  else if (forceNew || !queueZeroSlotChosen || !pools[slot].length) slot = rollQueueZeroSlot(queueZeroMix, pools);
  queueZeroSlotChosen = true;
  currentQueueZeroKind = slot;
  if (slot === "photos") {
    currentFeedItem = null;
    if (typeof renderMixPhotoQueueZero === "function" && renderMixPhotoQueueZero(forceNew, entering)) return true;
    currentQueueZeroKind = "balance"; return false;
  }
  if (slot !== "news") { currentFeedItem = null; return false; }
  const item = pickNextFeedItem("news", forceNew);
  if (!item) { currentQueueZeroKind = "balance"; return false; }
  if (!forceNew && card?.dataset.feedId === item.id) {
    _syncFeedVoteButtons(item.id, _currentFeedVote(item));
    return true;
  }
  deck.innerHTML = renderNewsQueueZeroHtml(item, entering);
  return true;
}

// HS630: nothing on this page skips ahead. These two only serve a photo's load failure and its Undo.
function showQueueZeroBalance() {
  currentQueueZeroKind = "balance"; queueZeroSlotChosen = true; currentFeedItem = null;
  if (typeof isFamilyCardShown === "function" && isFamilyCardShown() && typeof renderEmptyFamilyCard === "function") renderEmptyFamilyCard(false, false);
}
function showMixPhotoSlot() {
  if (typeof isFamilyCardShown !== "function" || !isFamilyCardShown()) return;
  currentQueueZeroKind = "photos"; queueZeroSlotChosen = true; currentFeedItem = null;
  if (typeof renderMixPhotoQueueZero === "function" && renderMixPhotoQueueZero(false, true)) return;
  showQueueZeroBalance();
}

async function postFeedVote(body) {
  try {
    const res = await _postJson("/api/feed-vote", body);
    if (!res?.ok) return "failed";
    if (body.reason === "hide") {
      const data = await res.json();
      if (Array.isArray(data.muted_item_ids)) data.muted_item_ids.forEach(id => feedMuted.add(id));
    }
    return "ok";
  }
  catch (_) { return "failed"; }
}

function advanceReading() {
  if (readerItemId) closeReaderSheet();
  if (typeof isFamilyCardShown === "function" && isFamilyCardShown()) {
    if (!maybeRenderMixFeedCard(true, true, true)) renderEmptyFamilyCard(true, true);
    _$("deck")?.querySelector(".qz-read-cue")?.focus();
  }
}

function _syncFeedVoteButtons(itemId, vote) {
  for (const host of [_$("deck"), _$("readerPage")]) {
    for (const button of host?.querySelectorAll(".feed-vote") || []) {
      if (button.dataset.feedId !== itemId) continue;
      const pressed = button.dataset.vote === vote;
      button.disabled = feedVotePending.has(itemId);
      button.classList.toggle("is-voted", pressed);
      button.setAttribute("aria-pressed", String(pressed));
    }
  }
}

async function feedVote(itemId, choice, btn) {
  const item = feedItems.find(it => it.id === itemId);
  if (!item || !["up", "down", "clear"].includes(choice) || feedVotePending.has(itemId)) return;
  const previous = _currentFeedVote(item);
  const vote = choice === "up" && previous === "up" ? "clear" : choice;
  const next = vote === "clear" ? "" : vote;
  _haptic();
  if (vote === "down" && previous === "down") {
    showFeedFeedback(item, btn, Promise.resolve("ok"));
    return "ok";
  }
  feedVotePending.add(itemId);
  feedLocalVotes.set(itemId, next);
  _syncFeedVoteButtons(itemId, next);
  const posted = postFeedVote({ item_id: itemId, kind: item.kind, vote });
  const panel = vote === "down" ? showFeedFeedback(item, btn, posted) : null;
  const result = await posted;
  feedVotePending.delete(itemId);
  if (result === "ok") {
    _syncFeedVoteButtons(itemId, next);
    item.seen = true;
    if (next === "up" && btn?.closest?.(".rdr-nav")) _toast("Liked · tap again to undo");
    if (vote !== "down") _removeFeedFeedback(itemId);
  } else {
    feedLocalVotes.set(itemId, previous);
    _syncFeedVoteButtons(itemId, previous);
    panel?.remove();
    if (panel) btn?.focus();
    _toast("Couldn't save that vote");
  }
  return result;
}

function renderMixSheetBody() {
  const body = _$("mixSheetBody"); if (!body || !mixDraft) return;
  const hasNews = visibleFeedItems("news").length > 0;
  if (typeof buildMixSheetBodyHtml === "function") {
    body.innerHTML = buildMixSheetBodyHtml(mixDraft, hasNews, mixSaving);
    return;
  }
  const rows = MIX_KEYS.map(k => `<div class="mix-row" data-mix-key="${k}"><span class="mix-row-label">${MIX_LABELS[k]}</span><span class="mix-row-pct ${_MIX_CLS[k]}">${mixDraft[k]}%</span></div>`).join("");
  body.innerHTML = `<p class="mix-sheet-sub">Choose what appears when your deck is clear.</p><div class="mix-rows">${rows}</div><div class="mix-actions"><button class="bal-btn" type="button" onclick="closeMixSheet()">Cancel</button><button class="mix-save-btn" id="mixSaveBtn" type="button" onclick="saveQueueZeroMix()"${mixSaving ? " disabled" : ""}>${mixSaving ? "Saving…" : "Save mix"}</button></div>`;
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
    _toast(`Mix saved · ${queueZeroMix.balance}% Balance · ${queueZeroMix.news}% Reading · ${queueZeroMix.photos}% Photos`);
  } catch (_) { _toast("Couldn't save mix"); }
  finally { mixSaving = false; if (mixDraft) renderMixSheetBody(); }
}

/* ---- Strict HTML-escaped Clean Reader Sheet ---- */

function resetReaderSheetState(page = _$("readerPage")) {
  if (!page) return;
  if (typeof page._edgeSwipeReset === "function") page._edgeSwipeReset();
  if (page.classList) page.classList.remove("dragging");
  if (page.style) { page.style.transform = ""; page.style.transition = ""; }
}

// The external-link mark on the above-the-fold Open original pill.
const _ORIG_ICON = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>';
function openReaderSheet(itemId) {
  const item = feedItems.find(it => it.id === itemId), page = _$("readerPage");
  if (!item || !page) return;
  _haptic(); resetReaderSheetState(page); readerItemId = item.id; feedSessionSeen.add(item.id);
  if (!item.seen) { item.seen = true; postFeedVote({ item_id: item.id, kind: item.kind, vote: "seen" }); }
  const { readMin, safeUrl, idAttr, curVote, meta } = _feedMeta(item);
  const publication = item.source || "Reading";
  const signOff = [item.author, publication, `${readMin} min read`].filter(Boolean).join(" · ");
  const bodyHtml = renderReaderMarkdown(item.body_md, 0, item.images) || (item.teaser ? `<p class="rdr-p">${esc(item.teaser)}</p>` : '<p class="rdr-p">No clean article text saved for this item.</p>');
  page.innerHTML = `<div class="detail-nav rdr-nav"><button class="nav-back" type="button" onclick="closeReaderSheet()"><svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="15 18 9 12 15 6"/></svg>Back</button><div class="rdr-nav-mid" title="${esc(publication)} · ${esc(item.title)}"><span>${esc(publication)} · </span>${esc(item.title)}</div><div class="rdr-nav-right">${_feedVoteBtnsHtml(idAttr, curVote, "rdr-top")}<span class="rdr-nav-div" aria-hidden="true"></span><button class="rdr-aa-btn" type="button" onclick="cycleReaderSize()" aria-label="Change reading text size" title="Text size">Aa</button></div></div><div class="rdr-tray" id="readerTray"></div><div class="detail-scroll rdr-scroll" id="readerScroll"><article class="rdr-inner" data-size="${esc(readerSize)}"><h1 class="rdr-title">${esc(item.title)}</h1>${(meta || safeUrl) ? `<div class="rdr-byline">${meta ? `<span class="rdr-byline-meta">${esc(meta)}</span>` : ""}${safeUrl ? `<a class="rdr-byline-orig" href="${esc(safeUrl)}" ${_EXT}><span>Open original</span>${_ORIG_ICON}</a>` : ""}</div>` : ""}<div class="rdr-body">${bodyHtml}</div><p class="rdr-sign-off">${esc(signOff)}</p><div class="rdr-foot"><div class="rdr-foot-votes">${_feedVoteBtnsHtml(idAttr, curVote, "rdr")}</div>${safeUrl ? `<a class="rdr-foot-orig" href="${esc(safeUrl)}" ${_EXT}>Open original ↗</a>` : ""}</div></article></div>`;
  bindReaderFigures(page, safeUrl);
  page.setAttribute("aria-hidden", "false"); page.classList.add("open"); _syncOv();
  page.querySelector(".nav-back")?.focus({ preventScroll: true });
}

function closeReaderSheet() {
  const page = _$("readerPage"); if (!page) return;
  page.querySelector(".feed-feedback")?.remove();
  resetReaderSheetState(page); page.classList.remove("open"); page.setAttribute("aria-hidden", "true"); readerItemId = null; _syncOv();
  _$("deck")?.querySelector(".qz-read-cue")?.focus({ preventScroll: true });
}
function cycleReaderSize() {
  readerSize = READER_SIZES[(READER_SIZES.indexOf(readerSize) + 1) % READER_SIZES.length];
  try { localStorage.setItem(READER_SIZE_KEY, readerSize); } catch (_) {}
  const inner = document.querySelector("#readerPage .rdr-inner"); if (inner) inner.setAttribute("data-size", readerSize);
  _haptic();
}
if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
  document.addEventListener("keydown", ev => {
    if (ev.key !== "Escape" || ev.defaultPrevented) return;
    if (_$("lightbox")?.classList.contains("open")) return;
    const rd = _$("readerPage"); if (rd && rd.classList.contains("open")) { ev.preventDefault(); closeReaderSheet(); return; }
    const ms = _$("mixSheet"); if (ms && !ms.hidden) { ev.preventDefault(); closeMixSheet(); }
  }, true);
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
