// Local private photo library for Empty-Deck Mix (Settings upload/delete + Home Photo card).
// Authenticated images are served on /api/photos/<id> (session cookie or Bearer).
// HS630: one calm photo in the quote frame; its one control hides it (Undo stores clear).

const MIX_PHOTO_ID_RE = /^[a-f0-9]{16,32}$/;
const MIX_PHOTO_MAX = 60;
const MIX_PHOTO_MAX_CLIENT_BYTES = 8 * 1024 * 1024;
const MIX_PHOTO_MAX_JSON_BYTES = 5_500_000; // Leave room for base64 within the 8 MiB request limit.

let mixPhotos = [];
let currentMixPhotoId = null;
let lastMixPhotoId = "";
try { lastMixPhotoId = localStorage.getItem("steer_photo_last_v1") || ""; } catch (_) {}
let mixPhotoUploading = false;
let mixPhotoProgress = "";
let mixPhotoError = "";
const mixPhotoDeleting = new Set();
const _mp$ = id => (typeof document !== "undefined" ? document.getElementById(id) : null);
const _mpSheet = () => { if (typeof renderMixSheetBody === "function") renderMixSheetBody(); };
const _mpHaptic = () => { if (typeof triggerHaptic === "function") triggerHaptic(); };
const _mpToast = (...a) => { if (typeof toast === "function") toast(...a); };
const _mpRedeck = id => { if (_mixPhotoShown(id) && typeof renderEmptyFamilyCard === "function") renderEmptyFamilyCard(true, true); };
const mixPhotoFailed = new Set(); // images that failed to load this session
// THE rule: a photo is in rotation only if, for the current sign-in, the newest LIVE /api/state read that
// STARTED AFTER that sign-in's last action on the photo says hidden:false. Pending votes, null or missing rows,
// cached paints, another sign-in's state and reads started earlier all keep it out.
let mixPhotoTick = 0; // orders read starts and vote actions
const mixPhotoReads = new Map(); // sign-in -> { at, rows: Map(id -> true | false | null) }, its newest live read
const mixPhotoActs = new Map(); // "sign-in id" -> { at, vote, pending }, that sign-in's last action on the photo
function mixPhotoReadMark() { return ++mixPhotoTick; } // api.js loadState: taken before /api/state (boot answer: 0)
const _mpAct = (auth, id) => mixPhotoActs.get(`${auth} ${id}`);
const _mpStamp = (auth, id, vote, pending) => mixPhotoActs.set(`${auth} ${id}`, { at: ++mixPhotoTick, vote, pending });
function _mixPhotoEligible(id, auth = _mixPhotoAuth()) {
  const read = mixPhotoReads.get(auth), act = _mpAct(auth, id);
  return Boolean(_mixPhotoStillCurrent() && read && read.rows.get(id) === false && !(act && (act.pending || act.at > read.at)));
}
// Settings flag only: this sign-in's own hide, or its newest live row says hidden.
function _mixPhotoMarkedHidden(id, auth = _mixPhotoAuth()) {
  const read = mixPhotoReads.get(auth), act = _mpAct(auth, id);
  return !_mixPhotoEligible(id, auth) && ((act && act.vote === "down") || (read && read.rows.get(id) === true));
}

function _cleanMixPhoto(raw) {
  if (!raw || typeof raw !== "object") return null;
  const id = String(raw.id || "").trim().toLowerCase();
  if (!MIX_PHOTO_ID_RE.test(id)) return null;
  return {
    id,
    url: `/api/photos/${id}`,
    width: typeof raw.width === "number" && Number.isFinite(raw.width) && raw.width > 0 ? Math.round(raw.width) : null,
    height: typeof raw.height === "number" && Number.isFinite(raw.height) && raw.height > 0 ? Math.round(raw.height) : null,
    created_at: String(raw.created_at || "").trim(),
  };
}

// live: a fresh /api/state answer; read: its start mark (0 = before any action, null = void for photos).
// A cached list only names the photos; it never makes one eligible.
function ingestMixPhotos(list, { live = false, read = 0 } = {}) {
  if (live && read === null) return void mixPhotoReads.delete(_mixPhotoAuth());
  const known = Array.isArray(list); // a live answer without a list still counts: it leaves nothing eligible
  if (!known && !live) return;
  const next = [], rows = new Map();
  for (const raw of known ? list : []) {
    const p = _cleanMixPhoto(raw);
    if (!p || rows.has(p.id)) continue;
    rows.set(p.id, typeof raw.hidden === "boolean" ? raw.hidden : null); // null: the server could not say
    next.push(p);
    if (next.length >= MIX_PHOTO_MAX) break;
  }
  if (live) {
    const auth = _mixPhotoAuth(), prev = mixPhotoReads.get(auth);
    if (!_mixPhotoStillCurrent() || (prev && prev.at > read)) return; // mixed-session, or older than one applied
    mixPhotoReads.set(auth, { at: read, rows });
  }
  if (known) mixPhotos = next;
  _afterMixPhotoIngest();
}

function _afterMixPhotoIngest() {
  if (currentMixPhotoId && !mixPhotos.some(p => p.id === currentMixPhotoId)) currentMixPhotoId = null;
  _refreshMixSheet();
}

function visibleMixPhotos() {
  const auth = _mixPhotoAuth();
  return mixPhotos.filter(p => _mixPhotoEligible(p.id, auth) && !mixPhotoFailed.has(p.id));
}

function mixPhotoRowDesc() {
  const n = mixPhotos.length;
  if (!n) return "0 photos added · Add from your phone below";
  const hidden = mixPhotos.filter(p => _mixPhotoMarkedHidden(p.id)).length;
  return `${n} ${n === 1 ? "photo" : "photos"}${hidden ? ` · ${hidden} hidden` : ""} · Stored privately on your server`;
}

function renderMixPhotosSectionHtml(draft) {
  const n = mixPhotos.length;
  const wantsPhotos = Boolean(draft && Number(draft.photos) > 0);
  const allHidden = n > 0 && mixPhotos.every(p => _mixPhotoMarkedHidden(p.id));
  const atCap = n >= MIX_PHOTO_MAX;
  const hintHtml = wantsPhotos && !n
    ? `<p class="mix-photo-hint">Add at least 1 photo below so photos appear when caught up.</p>`
    : (wantsPhotos && allHidden ? `<p class="mix-photo-hint">Every photo here is hidden. Add one below so photos appear when caught up.</p>` : "");
  const errHtml = mixPhotoError
    ? `<p class="mix-photo-err" role="alert">${esc(mixPhotoError)}</p>`
    : "";
  const btnLabel = mixPhotoUploading
    ? (mixPhotoProgress || "Adding…")
    : (atCap ? `Library full (${MIX_PHOTO_MAX} max)` : "+ Add photos");
  const thumbsHtml = n
    ? `<div class="mix-photo-grid" role="list" aria-label="Uploaded photos">${mixPhotos.map((p, i) => {
        const busy = mixPhotoDeleting.has(p.id);
        const hidden = _mixPhotoMarkedHidden(p.id);
        return `<div class="mix-photo-tile${busy ? " is-busy" : ""}${hidden ? " is-hidden" : ""}" role="listitem">`
          + `<img class="mix-photo-thumb" src="${esc(p.url)}" alt="Photo ${i + 1}${hidden ? ", hidden" : ""}" loading="lazy" decoding="async">`
          + (hidden ? `<span class="mix-photo-flag" aria-hidden="true">Hidden</span>` : "")
          + `<button class="mix-photo-del" type="button" data-photo-del="${esc(p.id)}" aria-label="Remove photo ${i + 1}"${busy ? " disabled" : ""} onclick="deleteMixPhoto(this.dataset.photoDel)">×</button>`
          + `</div>`;
      }).join("")}</div>`
    : `<p class="mix-photo-empty">No photos yet. Added photos stay private on your server with GPS/EXIF stripped.</p>`;
  return `<section class="mix-photos-sec" id="mixPhotosSec" aria-label="Your photos">`
    + `<div class="mix-photos-head">`
    + `<span class="mix-photos-kicker">YOUR PHOTOS${n ? ` (${n})` : ""}</span>`
    + `<button class="mix-photo-add" id="mixPhotoAddBtn" type="button" onclick="triggerMixPhotoPicker()"${mixPhotoUploading || atCap ? " disabled" : ""}>${esc(btnLabel)}</button>`
    + `<input class="mix-photo-input" id="mixPhotoInput" type="file" accept="image/*" multiple onchange="onMixPhotoFilesSelected(this)">`
    + `</div>`
    + `${hintHtml}${errHtml}${thumbsHtml}`
    + `</section>`;
}

function triggerMixPhotoPicker() {
  if (mixPhotoUploading || mixPhotos.length >= MIX_PHOTO_MAX) return;
  const input = _mp$("mixPhotoInput");
  if (input && typeof input.click === "function") {
    input.value = "";
    input.click();
  }
}

function _readFileAsDataUrl(file) {
  return new Promise((resolve, reject) => {
    if (typeof FileReader === "undefined") {
      reject(new Error("FileReader unavailable"));
      return;
    }
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(new Error("Couldn't read photo"));
    reader.readAsDataURL(file);
  });
}

async function _downscaleLargePhoto(file) {
  if (typeof document === "undefined") return null;
  let img = null, objUrl = "";
  try {
    if (typeof createImageBitmap === "function") {
      try { img = await createImageBitmap(file); } catch (_) {}
    }
    if (!img) {
      if (typeof Image === "undefined" || typeof URL.createObjectURL !== "function") return null;
      objUrl = URL.createObjectURL(file);
      img = await new Promise((res, rej) => {
        const el = new Image();
        el.onload = () => res(el);
        el.onerror = () => rej(new Error("Couldn't decode image"));
        el.src = objUrl;
      });
    }
    const width = img.naturalWidth || img.width, height = img.naturalHeight || img.height;
    if (!width || !height) return null;
    const scale = Math.min(1, 1600 / Math.max(width, height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(width * scale));
    canvas.height = Math.max(1, Math.round(height * scale));
    const ctx2d = canvas.getContext && canvas.getContext("2d");
    if (!ctx2d) return null;
    ctx2d.drawImage(img, 0, 0, canvas.width, canvas.height);
    const jpeg = canvas.toDataURL("image/jpeg", 0.88);
    return jpeg.startsWith("data:image/jpeg;base64,") ? jpeg : null;
  } catch (_) {
    return null;
  } finally {
    if (img && typeof img.close === "function") img.close();
    if (objUrl) URL.revokeObjectURL(objUrl);
  }
}

async function _fileToPhotoB64(file) {
  let dataUrl = "", filename = String(file.name || "photo");
  const head = new Uint8Array(await file.slice(0, 12).arrayBuffer());
  const matches = (offset, bytes) => bytes.every((byte, i) => head[offset + i] === byte);
  const supported = matches(0, [255, 216, 255])
    || matches(0, [137, 80, 78, 71, 13, 10, 26, 10])
    || (matches(0, [82, 73, 70, 70]) && matches(8, [87, 69, 66, 80]));
  const needsConversion = !supported;
  if (needsConversion || file.size > MIX_PHOTO_MAX_JSON_BYTES) {
    dataUrl = await _downscaleLargePhoto(file) || "";
    if (dataUrl) filename = filename.replace(/\.[^.]*$/, "") + ".jpg";
    else if (file.size > MIX_PHOTO_MAX_CLIENT_BYTES) throw new Error("Photo is too large; choose a smaller photo.");
  }
  if (!dataUrl && file.size > MIX_PHOTO_MAX_JSON_BYTES) return { filename, rawFile: file };
  if (!dataUrl) dataUrl = await _readFileAsDataUrl(file);
  const comma = dataUrl.indexOf(",");
  return { filename, dataB64: (comma >= 0 ? dataUrl.slice(comma + 1) : dataUrl).trim() };
}

function _refreshAfterPhotoChange() {
  _mpSheet();
  if (typeof syncSettingsMixRow === "function") syncSettingsMixRow();
  if (typeof isFamilyCardShown === "function" && isFamilyCardShown() && typeof renderEmptyFamilyCard === "function") {
    renderEmptyFamilyCard(false, false);
  }
}

async function uploadMixPhotoFiles(fileList) {
  const files = Array.from(fileList || []).filter(Boolean);
  if (!files.length || mixPhotoUploading) return { added: 0, failed: 0 };
  mixPhotoUploading = true;
  mixPhotoError = "";
  let added = 0;
  let failed = 0;
  let lastErr = "";
  for (let i = 0; i < files.length; i += 1) {
    if (mixPhotos.length >= MIX_PHOTO_MAX) {
      failed += files.length - i;
      lastErr = `Photo limit reached (${MIX_PHOTO_MAX} max).`;
      break;
    }
    mixPhotoProgress = `Adding ${i + 1} of ${files.length}…`;
    _mpSheet();
    const f = files[i];
    try {
      const { dataB64, filename, rawFile } = await _fileToPhotoB64(f);
      if (!dataB64 && !rawFile) throw new Error("Empty photo file");
      const res = await fetch("/api/photos", {
        method: "POST",
        headers: { "Content-Type": rawFile ? "application/octet-stream" : "application/json" },
        body: rawFile || JSON.stringify({ filename, data_b64: dataB64 }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res || !res.ok || !data.photo) {
        throw new Error((data && data.error) || `Upload failed (HTTP ${res ? res.status : "?"})`);
      }
      const clean = _cleanMixPhoto(data.photo); // in rotation from the next live read
      if (clean && !mixPhotos.some(p => p.id === clean.id)) {
        mixPhotos = [clean, ...mixPhotos].slice(0, MIX_PHOTO_MAX);
      }
      added += 1;
    } catch (err) {
      failed += 1;
      lastErr = (err && err.message) ? String(err.message) : "Couldn't upload photo";
    }
  }
  mixPhotoUploading = false;
  mixPhotoProgress = "";
  mixPhotoError = failed ? lastErr : "";
  _refreshAfterPhotoChange();
  if (added) _reconcileMixPhotos(_mixPhotoAuth());
  if (typeof toast === "function") {
    if (added && !failed) toast(added === 1 ? "Photo added" : `${added} photos added`);
    else if (added && failed) toast(`Added ${added} · ${failed} failed`);
    else if (failed) toast(lastErr || "Couldn't add photo");
  }
  return { added, failed };
}

function onMixPhotoFilesSelected(input) {
  if (!input || !input.files || !input.files.length) return;
  const chosen = Array.from(input.files);
  input.value = "";
  uploadMixPhotoFiles(chosen);
}

async function deleteMixPhoto(rawId) {
  const id = String(rawId || "").trim().toLowerCase();
  if (!MIX_PHOTO_ID_RE.test(id) || mixPhotoDeleting.has(id)) return false;
  _mpHaptic();
  mixPhotoDeleting.add(id);
  mixPhotoError = "";
  _mpSheet();
  try {
    const res = await fetch(`/api/photos/${encodeURIComponent(id)}`, { method: "DELETE" });
    const data = await res.json().catch(() => ({}));
    if (!res || (!res.ok && res.status !== 404)) {
      throw new Error((data && data.error) || "Couldn't remove photo");
    }
    mixPhotos = mixPhotos.filter(p => p.id !== id);
    if (currentMixPhotoId === id) currentMixPhotoId = null;
    _mpToast("Photo removed");
    return true;
  } catch (err) {
    mixPhotoError = (err && err.message) ? String(err.message) : "Couldn't remove photo";
    _mpToast(mixPhotoError);
    return false;
  } finally {
    mixPhotoDeleting.delete(id);
    _refreshAfterPhotoChange();
  }
}

function pickNextMixPhoto(forceNew = false) {
  const visible = visibleMixPhotos();
  if (!visible.length) {
    currentMixPhotoId = null;
    return null;
  }
  if (!forceNew && currentMixPhotoId) {
    const cur = visible.find(p => p.id === currentMixPhotoId);
    if (cur) return cur;
  }
  const previousId = currentMixPhotoId || lastMixPhotoId;
  const pool = visible.length > 1 && previousId
    ? visible.filter(p => p.id !== previousId)
    : visible;
  const chosen = pool[Math.floor(Math.random() * pool.length)] || visible[0];
  currentMixPhotoId = chosen.id;
  lastMixPhotoId = chosen.id;
  try { localStorage.setItem("steer_photo_last_v1", chosen.id); } catch (_) {}
  return chosen;
}

function _mixPhotoAlt(photo) {
  const d = new Date(photo.created_at);
  return Number.isNaN(d.getTime())
    ? "Photo you added"
    : `Photo you added on ${d.toLocaleDateString("en-GB", { day: "numeric", month: "short" })}`;
}

function renderMixPhotoCardHtml(photo, entering = false, forceNewBrow = false) {
  const brow = typeof pickNextClearBrow === "function" ? pickNextClearBrow(forceNewBrow) : "Quiet on the deck";
  const portrait = !(photo.width && photo.height) || photo.height >= photo.width;
  const svg = typeof FEED_THUMB_DOWN_SVG === "string" ? FEED_THUMB_DOWN_SVG : "";
  const label = "Don't show this photo again";
  const strip = typeof renderQuietPulseStrip === "function" ? renderQuietPulseStrip() : "";
  return `<div class="empty qz-photo-card${entering ? " is-entering" : ""}" data-photo-id="${esc(photo.id)}" data-feed-kind="photos">`
    + `<div class="empty-head"><div class="empty-kicker">${esc(brow)}</div>`
    + `<div class="empty-actions"><button class="empty-act qz-photo-hide" type="button" data-photo-id="${esc(photo.id)}" aria-label="${label}" title="${label}" onclick="hideMixPhoto(this.dataset.photoId)">${svg}</button></div></div>`
    + `<div class="qz-photo-frame ${portrait ? "is-portrait" : "is-landscape"}">`
    + `<img class="qz-photo-img" src="${esc(photo.url)}" alt="${esc(_mixPhotoAlt(photo))}" decoding="async"></div>`
    + `${strip}</div>`;
}

function _mixPhotoShown(id) {
  const deck = _mp$("deck");
  const card = deck && typeof deck.querySelector === "function" ? deck.querySelector(".qz-photo-card") : null;
  return Boolean(card && card.getAttribute("data-photo-id") === id);
}

// A vote is bound to its sign-in (revocation, epoch, page and device session) and needs that sign-in's own
// live read; a reply or Undo from another sign-in is dropped.
function _mixPhotoSessions() {
  const page = (typeof steerSession === "string" && steerSession) || (typeof confirmedSession === "function" ? confirmedSession() : "");
  let stored = "";
  try { stored = localStorage.getItem("steer_session_v1") || ""; } catch (_) {}
  return [page, stored];
}
function _mixPhotoAuth() {
  const gen = typeof getOfflineAuthGeneration === "function" ? getOfflineAuthGeneration() : 0;
  const epoch = typeof steerAuthEpoch === "function" ? steerAuthEpoch() : "";
  return `${gen}|${epoch}|${_mixPhotoSessions().join("|")}`;
}
// stillCurrent (photos): page session === device's, re-read now. Mixed = no read, eligibility or vote.
function _mixPhotoStillCurrent() {
  const [page, stored] = _mixPhotoSessions();
  return page === stored;
}
const _mpSame = auth => !(typeof steerSignedOut !== "undefined" && steerSignedOut) && _mixPhotoStillCurrent() && _mixPhotoAuth() === auth;
function _mixPhotoCanVote(auth) {
  return _mpSame(auth) && mixPhotoReads.has(auth) && !(typeof steerReadOnly === "function" && steerReadOnly(true));
}

// Success = the server's ack of this exact vote (not HTML, a 204 or a mismatch).
async function _postMixPhotoVote(id, vote) {
  try {
    const res = await fetch("/api/feed-vote", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ item_id: id, kind: "photo", vote }),
    });
    if (!res || res.status !== 200) return false;
    const ack = await res.json();
    return Boolean(ack && ack.ok === true && ack.item_id === id && ack.kind === "photo"
      && ack.vote === vote && ack.hidden === (vote === "down"));
  } catch (_) {
    return false;
  }
}

// Ask the server now: only a read started after the action can put the photo back.
function _reconcileMixPhotos(auth) {
  if (_mpSame(auth) && typeof loadState === "function") Promise.resolve(loadState(true)).catch(() => {});
}

async function hideMixPhoto(rawId) {
  const id = String(rawId || "").trim().toLowerCase();
  if (!mixPhotos.some(p => p.id === id)) return false;
  if (typeof steerReadOnly === "function" && steerReadOnly()) return false;
  if (!_mixPhotoStillCurrent()) return _mpToast("Sign-in changed. Reload Steer to continue."), false;
  const auth = _mixPhotoAuth();
  if (!_mixPhotoCanVote(auth) || _mpAct(auth, id)?.pending) return false;
  _mpHaptic();
  _mpStamp(auth, id, "down", true);
  if (currentMixPhotoId === id) currentMixPhotoId = null;
  _mpRedeck(id);
  _refreshMixSheet();
  const ok = await _postMixPhotoVote(id, "down");
  _mpStamp(auth, id, "down", false); // the outcome is unknown until a read started after this
  if (!_mpSame(auth)) return false;
  if (ok) _mpToast("Hidden. Won't show again.", () => undoHideMixPhoto(id, auth), 6000);
  else _mpToast("Couldn't confirm. Hidden until Steer answers.");
  _reconcileMixPhotos(auth);
  return ok;
}

// Undo sends clear; the photo returns only when a read started after the clear says hidden:false.
async function undoHideMixPhoto(id, auth) {
  if (!_mixPhotoCanVote(auth) || !mixPhotos.some(p => p.id === id) || _mpAct(auth, id)?.pending) return false;
  _mpStamp(auth, id, "clear", true);
  const ok = await _postMixPhotoVote(id, "clear");
  _mpStamp(auth, id, "clear", false);
  if (!_mpSame(auth)) return false;
  if (!ok) {
    _mpToast("Couldn't undo. The photo stays hidden.");
    _reconcileMixPhotos(auth);
    return false;
  }
  if (typeof loadState === "function") await Promise.resolve(loadState(true)).catch(() => {});
  if (_mpSame(auth) && _mixPhotoEligible(id, auth)) {
    currentMixPhotoId = id;
    if (typeof showMixPhotoSlot === "function") showMixPhotoSlot();
  }
  _refreshMixSheet();
  return true;
}

function _refreshMixSheet() {
  const sheet = _mp$("mixSheet");
  if (sheet && !sheet.hidden && typeof renderMixSheetBody === "function") renderMixSheetBody();
}

// A failed image falls back to a Balance quote.
function onMixPhotoLoadError(id) {
  mixPhotoFailed.add(id);
  if (currentMixPhotoId === id) currentMixPhotoId = null;
  if (!_mixPhotoShown(id)) return;
  if (typeof showQueueZeroBalance === "function") showQueueZeroBalance();
  else if (typeof renderEmptyFamilyCard === "function") renderEmptyFamilyCard(false, false);
}

function mixRowDescription(k) {
  if (k === "balance") return "Calm screen-break prompts";
  if (k === "news") return "Clean articles from your local feeds";
  return mixPhotoRowDesc();
}

function buildMixSheetBodyHtml(draft, hasNews, saving) {
  const keys = ["balance", "news", "photos"];
  const labels = { balance: "Balance", news: "Reading", photos: "Photos" };
  const clsMap = { balance: "is-bal", news: "is-news", photos: "is-photos" };
  const rowsHtml = keys.map(k => {
    const val = draft[k], cls = clsMap[k], lbl = labels[k];
    return `<div class="mix-row" data-mix-key="${k}"><div class="mix-row-head"><span class="mix-row-label">${lbl}</span>`
      + `<div class="mix-row-ctrl"><button class="mix-step" type="button" aria-label="Decrease ${lbl}" onclick="stepMixWeight('${k}',-5)"${val <= 0 ? " disabled" : ""}>−</button>`
      + `<span class="mix-row-pct ${cls}">${val}%</span>`
      + `<button class="mix-step" type="button" aria-label="Increase ${lbl}" onclick="stepMixWeight('${k}',5)"${val >= 100 ? " disabled" : ""}>+</button></div></div>`
      + `<div class="mix-row-desc">${esc(mixRowDescription(k))}</div>`
      + `<div class="mix-row-bar" aria-hidden="true"><span class="mix-row-fill ${cls}" style="width:${val}%"></span></div>`
      + `<input class="mix-slider ${cls}" type="range" min="0" max="100" step="5" value="${val}" aria-label="${lbl} percentage" oninput="onMixSliderInput('${k}',this.value)"></div>`;
  }).join("");
  const hint = (draft.news > 0 && !hasNews)
    ? `<p class="mix-hint">No articles saved yet — Balance fills in automatically until reading items arrive.</p>`
    : "";
  return `<p class="mix-sheet-sub">Choose what appears when your deck is clear.</p>`
    + `<div class="mix-rows">${rowsHtml}</div>`
    + `${hint}${renderMixPhotosSectionHtml(draft)}`
    + `<div class="mix-actions"><button class="bal-btn" type="button" onclick="closeMixSheet()">Cancel</button>`
    + `<button class="mix-save-btn" id="mixSaveBtn" type="button" onclick="saveQueueZeroMix()"${saving ? " disabled" : ""}>${saving ? "Saving…" : "Save mix"}</button></div>`;
}

function renderMixPhotoQueueZero(forceNew = false, entering = false) {
  const deck = _mp$("deck");
  if (!deck) return false;
  const photo = pickNextMixPhoto(forceNew);
  if (!photo) return false;
  // A poll keeps the same card (a rebuild would reload the no-store image); only the strip refreshes.
  if (!forceNew && _mixPhotoShown(photo.id)) {
    const card = deck.querySelector(".qz-photo-card");
    const old = card && card.querySelector("details.quiet-strip");
    const strip = typeof renderQuietPulseStrip === "function" ? renderQuietPulseStrip() : "";
    if (old) { if (strip) old.outerHTML = strip; else old.remove(); }
    else if (card && strip) card.insertAdjacentHTML("beforeend", strip);
    return true;
  }
  deck.innerHTML = renderMixPhotoCardHtml(photo, entering, forceNew);
  const img = typeof deck.querySelector === "function" ? deck.querySelector(".qz-photo-img") : null;
  if (img && typeof img.addEventListener === "function") {
    img.addEventListener("error", () => onMixPhotoLoadError(photo.id), { once: true });
  }
  return true;
}
