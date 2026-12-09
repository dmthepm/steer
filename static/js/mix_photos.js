// Local private photo library for Empty-Deck Mix (Settings upload/delete + Home Photo card).
// Server serves authenticated images on /api/photos/<id> via Steer's session cookie (or Bearer).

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

function ingestMixPhotos(list) {
  if (!Array.isArray(list)) return;
  const next = [];
  const seen = new Set();
  for (const raw of list) {
    const p = _cleanMixPhoto(raw);
    if (!p || seen.has(p.id)) continue;
    seen.add(p.id);
    next.push(p);
    if (next.length >= MIX_PHOTO_MAX) break;
  }
  mixPhotos = next;
  if (currentMixPhotoId && !mixPhotos.some(p => p.id === currentMixPhotoId)) currentMixPhotoId = null;
  if (typeof renderMixSheetBody === "function") {
    const sheet = typeof document !== "undefined" ? document.getElementById("mixSheet") : null;
    if (sheet && !sheet.hidden) renderMixSheetBody();
  }
}

function visibleMixPhotos() {
  return mixPhotos.slice();
}

function mixPhotoRowDesc() {
  const n = mixPhotos.length;
  if (!n) return "0 photos added · Add from your phone below";
  return `${n} ${n === 1 ? "photo" : "photos"} · Stored privately on your server`;
}

function renderMixPhotosSectionHtml(draft) {
  const n = mixPhotos.length;
  const needsHint = Boolean(draft && Number(draft.photos) > 0 && n === 0);
  const atCap = n >= MIX_PHOTO_MAX;
  const hintHtml = needsHint
    ? `<p class="mix-photo-hint">Add at least 1 photo below so photos appear when caught up.</p>`
    : "";
  const errHtml = mixPhotoError
    ? `<p class="mix-photo-err" role="alert">${esc(mixPhotoError)}</p>`
    : "";
  const btnLabel = mixPhotoUploading
    ? (mixPhotoProgress || "Adding…")
    : (atCap ? `Library full (${MIX_PHOTO_MAX} max)` : "+ Add photos");
  const thumbsHtml = n
    ? `<div class="mix-photo-grid" role="list" aria-label="Uploaded photos">${mixPhotos.map((p, i) => {
        const busy = mixPhotoDeleting.has(p.id);
        return `<div class="mix-photo-tile${busy ? " is-busy" : ""}" role="listitem">`
          + `<img class="mix-photo-thumb" src="${esc(p.url)}" alt="Photo ${i + 1}" loading="lazy" decoding="async">`
          + `<button class="mix-photo-del" type="button" data-photo-del="${esc(p.id)}" aria-label="Remove photo ${i + 1}"${busy ? " disabled" : ""} onclick="deleteMixPhoto(this.dataset.photoDel)">×</button>`
          + `</div>`;
      }).join("")}</div>`
    : `<p class="mix-photo-empty">No photos yet. Added photos stay private on your server with GPS/EXIF stripped.</p>`;
  return `<section class="mix-photos-sec" id="mixPhotosSec" aria-label="Your photos">`
    + `<div class="mix-photos-head">`
    + `<span class="mix-photos-kicker">YOUR PHOTOS${n ? ` (${n})` : ""}</span>`
    + `<button class="mix-photo-add" id="mixPhotoAddBtn" type="button" onclick="triggerMixPhotoPicker()"${mixPhotoUploading || atCap ? " disabled" : ""}>${esc(btnLabel)}</button>`
    + `<input class="mix-photo-input" id="mixPhotoInput" type="file" accept="image/*,.heic,.heif" multiple onchange="onMixPhotoFilesSelected(this)">`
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
      const clean = _cleanMixPhoto(data.photo);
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
  if (!mixPhotos.length) {
    currentMixPhotoId = null;
    return null;
  }
  if (!forceNew && currentMixPhotoId) {
    const cur = mixPhotos.find(p => p.id === currentMixPhotoId);
    if (cur) return cur;
  }
  const previousId = currentMixPhotoId || lastMixPhotoId;
  const pool = mixPhotos.length > 1 && previousId
    ? mixPhotos.filter(p => p.id !== previousId)
    : mixPhotos;
  const chosen = pool[Math.floor(Math.random() * pool.length)] || mixPhotos[0];
  currentMixPhotoId = chosen.id;
  lastMixPhotoId = chosen.id;
  try { localStorage.setItem("steer_photo_last_v1", chosen.id); } catch (_) {}
  return chosen;
}

function openMixPhotoLightbox(photoId, triggerEl) {
  if (!mixPhotos.length || typeof openLightboxUrls !== "function") return;
  const idx = Math.max(0, mixPhotos.findIndex(p => p.id === photoId));
  openLightboxUrls(mixPhotos.map(p => p.url), idx, triggerEl || null);
}

function nextMixPhotoCard(ev) {
  if (ev && typeof ev.stopPropagation === "function") ev.stopPropagation();
  if (typeof triggerHaptic === "function") triggerHaptic();
  if (typeof renderEmptyFamilyCard === "function") renderEmptyFamilyCard(true, true);
}

function renderMixPhotoCardHtml(photo, entering = false) {
  const total = mixPhotos.length;
  const pos = Math.max(1, mixPhotos.findIndex(p => p.id === photo.id) + 1);
  const kicker = `PHOTO · ${pos} OF ${total}`;
  const nextBtn = `<button class="qz-photo-next" type="button" onclick="nextMixPhotoCard(event)" aria-label="Next card">Next ›</button>`;
  const strip = typeof renderQuietPulseStrip === "function" ? renderQuietPulseStrip() : "";
  return `<div class="empty qz-photo-card${entering ? " is-entering" : ""}" data-photo-id="${esc(photo.id)}" data-feed-kind="photos">`
    + `<div class="empty-head"><div class="empty-kicker qz-kicker"><span class="qz-sq is-photos" aria-hidden="true"></span>${esc(kicker)}</div>${nextBtn}</div>`
    + `<button class="qz-photo-btn" type="button" onclick="openMixPhotoLightbox('${esc(photo.id)}',this)" aria-label="View photo ${pos} of ${total} full screen">`
    + `<img class="qz-photo-img" src="${esc(photo.url)}" alt="Your photo ${pos} of ${total}" decoding="async">`
    + `</button>`
    + `${strip}</div>`;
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
  deck.innerHTML = renderMixPhotoCardHtml(photo, entering);
  return true;
}
