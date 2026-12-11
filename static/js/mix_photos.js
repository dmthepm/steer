// Local private photo library for Empty-Deck Mix (Settings upload/delete + Home Photo card).
// Server serves authenticated images on /api/photos/<id> via Steer's session cookie (or Bearer).
// HS630: one calm photo in the quote frame; its one control hides it everywhere (Undo stores clear).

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
const mixPhotoLocalVotes = new Map(); // id -> "down" | "" until /api/state agrees
const mixPhotoVotePending = new Set();
const mixPhotoFailed = new Set(); // images that failed to load this session
// Unconfirmed Undo: hidden until a live answer for the same sign-in reports it (a cache never does).
const mixPhotoUnsettled = new Map(); // id -> sign-in key of the unconfirmed Undo
const mixPhotoLiveHidden = new Map(); // id -> hidden flag from the last live answer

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
    // Not a boolean = the server could not read its votes: out of rotation until it can.
    hidden: typeof raw.hidden === "boolean" ? raw.hidden : null,
  };
}

function _mixPhotoHidden(p) {
  if (p.hidden === null || mixPhotoUnsettled.has(p.id)) return true;
  return mixPhotoLocalVotes.has(p.id) ? mixPhotoLocalVotes.get(p.id) === "down" : p.hidden;
}

// live = a fresh server answer (api.js: !fromCache). A snapshot never un-hides what the last live answer hid.
function ingestMixPhotos(list, { live = false } = {}) {
  if (!Array.isArray(list)) return;
  const next = [];
  const seen = new Set();
  for (const raw of list) {
    const p = _cleanMixPhoto(raw);
    if (!p || seen.has(p.id)) continue;
    seen.add(p.id);
    if (!live && p.hidden === false && mixPhotoLiveHidden.has(p.id)) p.hidden = mixPhotoLiveHidden.get(p.id);
    next.push(p);
    if (next.length >= MIX_PHOTO_MAX) break;
  }
  mixPhotos = next;
  if (!live) return _afterMixPhotoIngest();
  mixPhotoLiveHidden.clear();
  for (const p of mixPhotos) mixPhotoLiveHidden.set(p.id, p.hidden);
  const auth = _mixPhotoAuth();
  for (const [id, undoAuth] of mixPhotoUnsettled) {
    const p = mixPhotos.find(x => x.id === id);
    if (mixPhotoVotePending.has(id) || (p && (undoAuth !== auth || p.hidden === null))) continue;
    mixPhotoUnsettled.delete(id);
    mixPhotoLocalVotes.delete(id); // the server's flag decides from here
  }
  for (const [id, vote] of mixPhotoLocalVotes) {
    const p = mixPhotos.find(x => x.id === id);
    if (!mixPhotoVotePending.has(id) && (!p || (p.hidden !== null && (p.hidden ? "down" : "") === vote))) mixPhotoLocalVotes.delete(id);
  }
  _afterMixPhotoIngest();
}

function _afterMixPhotoIngest() {
  if (currentMixPhotoId && !mixPhotos.some(p => p.id === currentMixPhotoId)) currentMixPhotoId = null;
  if (typeof renderMixSheetBody === "function") {
    const sheet = typeof document !== "undefined" ? document.getElementById("mixSheet") : null;
    if (sheet && !sheet.hidden) renderMixSheetBody();
  }
}

function visibleMixPhotos() {
  return mixPhotos.filter(p => !_mixPhotoHidden(p) && !mixPhotoFailed.has(p.id));
}

function mixPhotoRowDesc() {
  const n = mixPhotos.length;
  if (!n) return "0 photos added · Add from your phone below";
  const hidden = mixPhotos.filter(p => p.hidden !== null && _mixPhotoHidden(p)).length;
  return `${n} ${n === 1 ? "photo" : "photos"}${hidden ? ` · ${hidden} hidden` : ""} · Stored privately on your server`;
}

function renderMixPhotosSectionHtml(draft) {
  const n = mixPhotos.length;
  const wantsPhotos = Boolean(draft && Number(draft.photos) > 0);
  const allHidden = n > 0 && mixPhotos.every(p => p.hidden !== null && _mixPhotoHidden(p));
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
        const hidden = p.hidden !== null && _mixPhotoHidden(p);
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
  const input = typeof document !== "undefined" ? document.getElementById("mixPhotoInput") : null;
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
  if (typeof renderMixSheetBody === "function") renderMixSheetBody();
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
    if (typeof renderMixSheetBody === "function") renderMixSheetBody();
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
      const clean = _cleanMixPhoto({ ...data.photo, hidden: false }); // a new random id has no votes yet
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
  if (typeof triggerHaptic === "function") triggerHaptic();
  mixPhotoDeleting.add(id);
  mixPhotoError = "";
  if (typeof renderMixSheetBody === "function") renderMixSheetBody();
  try {
    const res = await fetch(`/api/photos/${encodeURIComponent(id)}`, { method: "DELETE" });
    const data = await res.json().catch(() => ({}));
    if (!res || (!res.ok && res.status !== 404)) {
      throw new Error((data && data.error) || "Couldn't remove photo");
    }
    mixPhotos = mixPhotos.filter(p => p.id !== id);
    mixPhotoLocalVotes.delete(id);
    if (currentMixPhotoId === id) currentMixPhotoId = null;
    if (typeof toast === "function") toast("Photo removed");
    return true;
  } catch (err) {
    mixPhotoError = (err && err.message) ? String(err.message) : "Couldn't remove photo";
    if (typeof toast === "function") toast(mixPhotoError);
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
  const deck = typeof document !== "undefined" ? document.getElementById("deck") : null;
  const card = deck && typeof deck.querySelector === "function" ? deck.querySelector(".qz-photo-card") : null;
  return Boolean(card && card.getAttribute("data-photo-id") === id);
}

// A vote belongs to its sign-in: revocation generation, auth epoch and confirmed session (page and device), so a
// session switch counts without a 401. Hide and Undo send only on a writable open; a reply or Undo from an
// earlier sign-in is dropped and sends nothing.
function _mixPhotoAuth() {
  const gen = typeof getOfflineAuthGeneration === "function" ? getOfflineAuthGeneration() : 0;
  const epoch = typeof steerAuthEpoch === "function" ? steerAuthEpoch() : "";
  const session = typeof confirmedSession === "function" ? confirmedSession() : "";
  let stored = "";
  try { stored = localStorage.getItem("steer_session_v1") || ""; } catch (_) {}
  return `${gen}|${epoch}|${session}|${stored}`;
}
function _mixPhotoSignedOut() { return typeof steerSignedOut !== "undefined" && Boolean(steerSignedOut); }
function _mixPhotoCanVote(auth) {
  return !_mixPhotoSignedOut() && _mixPhotoAuth() === auth && !(typeof steerReadOnly === "function" && steerReadOnly(true));
}

// Success is only the server's acknowledgement of this exact vote (not HTML, a 204 or a mismatch).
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

// An unconfirmed vote may have been stored: ask the server; only its live answer settles it.
function _reconcileMixPhotos(auth) {
  if (_mixPhotoAuth() === auth && typeof loadState === "function") Promise.resolve(loadState(true)).catch(() => {});
}

async function hideMixPhoto(rawId) {
  const id = String(rawId || "").trim().toLowerCase();
  if (!mixPhotos.some(p => p.id === id) || mixPhotoVotePending.has(id)) return false;
  if (typeof steerReadOnly === "function" && steerReadOnly()) return false;
  const auth = _mixPhotoAuth();
  if (!_mixPhotoCanVote(auth)) return false;
  if (typeof triggerHaptic === "function") triggerHaptic();
  mixPhotoVotePending.add(id);
  mixPhotoLocalVotes.set(id, "down");
  if (currentMixPhotoId === id) currentMixPhotoId = null;
  if (_mixPhotoShown(id) && typeof renderEmptyFamilyCard === "function") renderEmptyFamilyCard(true, true);
  _refreshMixSheet();
  const ok = await _postMixPhotoVote(id, "down");
  mixPhotoVotePending.delete(id);
  if (_mixPhotoSignedOut() || _mixPhotoAuth() !== auth) {
    mixPhotoLocalVotes.delete(id);
    return false;
  }
  if (!ok) {
    mixPhotoLocalVotes.delete(id);
    _refreshMixSheet();
    if (typeof toast === "function") toast("Couldn't hide that photo");
    _reconcileMixPhotos(auth);
    return false;
  }
  mixPhotoUnsettled.delete(id);
  if (typeof toast === "function") toast("Hidden. Won't show again.", () => undoHideMixPhoto(id, auth), 6000);
  return true;
}

// The photo comes back only once the server has confirmed the clear for this sign-in.
async function undoHideMixPhoto(id, auth) {
  if (!_mixPhotoCanVote(auth)) return false;
  if (!mixPhotos.some(p => p.id === id) || mixPhotoVotePending.has(id)) return false;
  mixPhotoVotePending.add(id);
  const ok = await _postMixPhotoVote(id, "clear");
  mixPhotoVotePending.delete(id);
  if (_mixPhotoSignedOut() || _mixPhotoAuth() !== auth) return false;
  if (!ok) {
    mixPhotoLocalVotes.set(id, "down");
    mixPhotoUnsettled.set(id, auth);
    if (currentMixPhotoId === id) currentMixPhotoId = null;
    if (_mixPhotoShown(id) && typeof renderEmptyFamilyCard === "function") renderEmptyFamilyCard(true, true);
    _refreshMixSheet();
    if (typeof toast === "function") toast("Couldn't undo. The photo stays hidden.");
    _reconcileMixPhotos(auth);
    return false;
  }
  mixPhotoUnsettled.delete(id);
  mixPhotoLocalVotes.set(id, "");
  currentMixPhotoId = id;
  if (typeof showMixPhotoSlot === "function") showMixPhotoSlot();
  _refreshMixSheet();
  return true;
}

function _refreshMixSheet() {
  const sheet = typeof document !== "undefined" ? document.getElementById("mixSheet") : null;
  if (sheet && !sheet.hidden && typeof renderMixSheetBody === "function") renderMixSheetBody();
}

// An image that fails to load falls back to a Balance quote.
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
  const deck = typeof document !== "undefined" ? document.getElementById("deck") : null;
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
