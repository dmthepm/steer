// Picking and shrinking images, shared by every composer (readDumpFiles, ui_helpers.js) and the Empty-deck mix
// photo library (mix_photos.js). A photo is made small on the phone, before it is uploaded.

const PHOTO_MAX_EDGE = 1600;
const SCREENSHOT_MAX_EDGE = 2048; // a PNG is usually a screenshot: its small text has to stay readable
const PHOTO_QUALITY = 0.82;
const PHOTO_KEEP_BYTES = 450 * 1024; // a PNG, JPEG or WebP this small goes up as it is
const ATTACH_FILE_MAX = 10 * 1024 * 1024;

function readFileDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(new Error("Couldn't read file"));
    reader.readAsDataURL(file);
  });
}

// Upright pixels either way: from-image applies the EXIF rotation, and an <img> applies it by itself.
async function _decodeImageFile(file) {
  if (typeof createImageBitmap === "function") {
    try { return await createImageBitmap(file, { imageOrientation: "from-image" }); } catch (_) {}
  }
  const url = URL.createObjectURL(file), el = new Image();
  el.close = () => URL.revokeObjectURL(url); // like an ImageBitmap: the caller closes it once drawn
  return new Promise((resolve, reject) => {
    el.onload = () => resolve(el);
    el.onerror = () => { el.close(); reject(new Error("Couldn't decode image")); };
    el.src = url;
  });
}

/**
 * A smaller JPEG data: URL of an image file, or "" when the original should be sent: already small, a GIF or SVG,
 * no smaller as a JPEG, or this browser cannot decode it. web: false for a format the server or another browser may
 * not read (HEIC), which is converted whatever its size.
 */
async function shrinkImageFile(file, { web = true } = {}) {
  if (/^image\/(gif|svg)/i.test(file.type || "") || (web && file.size <= PHOTO_KEEP_BYTES)) return "";
  let img = null;
  try {
    img = await _decodeImageFile(file);
    const w = img.naturalWidth || img.width, h = img.naturalHeight || img.height;
    if (!w || !h) return "";
    const scale = Math.min(1, (/png/i.test(file.type || "") ? SCREENSHOT_MAX_EDGE : PHOTO_MAX_EDGE) / Math.max(w, h));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(w * scale));
    canvas.height = Math.max(1, Math.round(h * scale));
    const c2d = canvas.getContext("2d");
    c2d.fillStyle = "#fff"; // a JPEG has no transparency: clear pixels become white, not black
    c2d.fillRect(0, 0, canvas.width, canvas.height);
    c2d.drawImage(img, 0, 0, canvas.width, canvas.height);
    const url = canvas.toDataURL("image/jpeg", PHOTO_QUALITY);
    if (!url.startsWith("data:image/jpeg;base64,")) return "";
    return web && dataUrlBytes(url) >= file.size ? "" : url;
  } catch (_) {
    return "";
  } finally {
    if (img && typeof img.close === "function") img.close();
  }
}

function dataUrlBytes(url) {
  return Math.floor((url.length - url.indexOf(",") - 1) * 0.75);
}

/** One picked image as a composer attachment. Over the limit and not shrinkable: its size, and no data. */
async function encodeImageFile(file) {
  const web = /^image\/(png|jpeg|webp)$/i.test(file.type || "");
  const small = await shrinkImageFile(file, { web });
  const url = small || (file.size <= ATTACH_FILE_MAX ? await readFileDataUrl(file) : "");
  return {
    data_b64: url.slice(url.indexOf(",") + 1), previewUrl: url, size: small ? dataUrlBytes(small) : file.size,
    mime: small ? "image/jpeg" : file.type || "image/png", ext: small ? ".jpg" : null,
  };
}

/**
 * The + button of every composer. A mouse gets the one picker for everything. A phone is asked Photos or Files
 * first, because its photo library is offered whole, with multi-select, only to a plain image/* picker.
 */
function openAttachPicker(input, btn) {
  const touch = typeof matchMedia === "function" && matchMedia("(pointer: coarse)").matches;
  if (!touch || !btn || typeof btn.showPopover !== "function") return input.click();
  if (performance.now() - (btn._attachMenuShut || -1000) < 80) return; // this same tap on + just closed the menu
  const all = input.dataset.accept || (input.dataset.accept = input.accept);
  const menu = document.createElement("div");
  menu.className = "attach-menu";
  menu.popover = "auto";
  menu.setAttribute("role", "group");
  menu.setAttribute("aria-label", "Attach");
  menu.innerHTML = `<button type="button" data-attach="photos">Photos</button><button type="button" data-attach="files">Files</button>`;
  menu.addEventListener("beforetoggle", ev => { if (ev.newState === "closed") btn._attachMenuShut = performance.now(); });
  menu.addEventListener("toggle", ev => { if (ev.newState === "closed") menu.remove(); });
  menu.addEventListener("click", ev => {
    const kind = ev.target.closest("[data-attach]")?.dataset.attach;
    if (!kind) return;
    input.accept = kind === "photos" ? "image/*" : all.replace("image/*,", "");
    menu.hidePopover();
    input.click();
  });
  document.body.appendChild(menu);
  menu.showPopover();
  const r = btn.getBoundingClientRect();
  menu.style.left = `${Math.round(r.left)}px`;
  menu.style.top = `${Math.round(Math.max(8, r.top - menu.offsetHeight - 8))}px`;
  if (btn.matches(":focus-visible")) menu.querySelector("button").focus();
}
