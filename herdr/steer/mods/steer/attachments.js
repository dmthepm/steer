// Attachments for Steer composers (Slice 3): Quick Dump, inline Reply and Follow-up.
//
// Matches the live server exactly (deck_attachments.py + deck_pwa.py, mirrored by
// static/js/api.js): JSON body `attachments: [{ name, mime, data_b64 }]`, at most 4 files,
// 10 MiB decoded per file, 20 MiB decoded total, 30 MiB request body, extensions .png .jpg .jpeg .webp .heic
// .md .markdown .txt .csv .json .pdf .docx .xlsx .pptx (the server refuses everything else, GIF and SVG included).
//
// Files come from pickFiles() or a .on_drop() target. Each one is read by PY_READ_ATTACHMENT,
// a descriptor-safe python3 helper (lstat + O_NOFOLLOW, regular files only, same inode,
// size cap before reading, magic bytes for images, strict UTF-8 for text). No tokens are
// involved and no file I/O ever runs inside render().

import { div } from "gpui-kit";
import { h_flex } from "gpui-base";
import * as herdr from "herdr";
import { actionButton, iconEl, typeScale } from "./ui.js";

export const MAX_ATTACHMENTS = 4;
export const MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024;
export const MAX_UPLOAD_BODY_BYTES = 30 * 1024 * 1024;
export const MAX_TOTAL_ATTACHMENT_BYTES = 20 * 1024 * 1024;
/** Room kept for text, links and JSON framing inside the 30 MiB body. */
export const BODY_RESERVE_BYTES = 128 * 1024;

export const ATTACHMENT_MIME = Object.freeze(Object.assign(Object.create(null), {
  png: "image/png",
  jpg: "image/jpeg",
  jpeg: "image/jpeg",
  webp: "image/webp",
  heic: "image/heic",
  md: "text/markdown",
  markdown: "text/markdown",
  txt: "text/plain",
  csv: "text/csv",
  json: "application/json",
  pdf: "application/pdf",
  docx: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  xlsx: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  pptx: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}));

const CONTROL_RE = /[\u0000-\u001F\u007F]/;

export const PY_READ_ATTACHMENT = String.raw`
import base64, io, json, os, re, stat, struct, sys, zipfile

MIME = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp", "heic": "image/heic",
        "md": "text/markdown", "markdown": "text/markdown", "txt": "text/plain", "csv": "text/csv", "json": "application/json", "pdf": "application/pdf",
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation"}
HEIC_BRANDS = (b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1")


def emit(obj, code):
    sys.stdout.write(json.dumps(obj))
    sys.stdout.flush()
    sys.exit(code)


def fail(reason):
    emit({"ok": False, "error": reason}, 3)


def image_ok(ext, data):
    if ext == "png":
        return data.startswith(bytes.fromhex("89504e470d0a1a0a"))
    if ext in ("jpg", "jpeg"):
        return data[:3] == bytes.fromhex("ffd8ff")
    if ext == "webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if ext == "heic":
        return len(data) >= 12 and data[4:8] == b"ftyp" and data[8:12] in HEIC_BRANDS
    return False


def main():
    if len(sys.argv) != 3 or not sys.argv[2].isdigit():
        fail("invalid")
    path = sys.argv[1]
    cap = min(int(sys.argv[2]), 10 * 1024 * 1024)
    if not path or not os.path.isabs(path) or len(path) > 4096 or any(ord(c) < 32 or ord(c) == 127 for c in path):
        fail("invalid")
    leaf = os.path.basename(path)
    ext = leaf.rsplit(".", 1)[-1].lower() if "." in leaf else ""
    if ext not in MIME:
        fail("type")
    try:
        lst = os.lstat(path)
    except OSError:
        fail("missing")
    if stat.S_ISLNK(lst.st_mode):
        fail("symlink")
    if not stat.S_ISREG(lst.st_mode):
        fail("not_file")
    if lst.st_size > cap:
        fail("too_large")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOCTTY", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        fail("unreadable")
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or (st.st_dev, st.st_ino) != (lst.st_dev, lst.st_ino):
            fail("not_file")
        if st.st_size > cap:
            fail("too_large")
        chunks = []
        total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > cap:
                fail("too_large")
            chunks.append(chunk)
    finally:
        os.close(fd)
    data = b"".join(chunks)
    if not data:
        fail("empty")
    if MIME[ext].startswith("image/"):
        if not image_ok(ext, data):
            fail("bad_type")
    elif ext in ("pdf", "docx", "xlsx", "pptx"):
        if ext == "pdf":
            if not data.startswith(b"%PDF-"):
                fail("bad_type")
        else:
            if not data.startswith(b"PK\x03\x04"):
                fail("bad_type")
            root = {"docx": "word/", "xlsx": "xl/", "pptx": "ppt/"}[ext]
            try:
                with zipfile.ZipFile(io.BytesIO(data)) as archive:
                    members = archive.infolist()
                    names = {m.filename for m in members}
                    if (len(members) > 2000 or len(names) != len(members) or "[Content_Types].xml" not in names
                            or not any(n.startswith(root) and not n.endswith("/") for n in names)):
                        fail("bad_type")
                    for m in members:
                        fn = m.filename
                        tr = fn[:-1] if fn.endswith("/") else fn
                        if (not fn or "\\" in fn or fn.startswith("/") or not tr
                                or any(ord(c) < 32 or ord(c) == 127 for c in fn)
                                or any(p in ("", ".", "..") or ":" in p for p in tr.split("/"))
                                or ((m.external_attr >> 16) & 0o170000) == 0o120000
                                or (m.flag_bits & 1) or m.compress_size < 0):
                            fail("bad_type")
                        off = m.header_offset
                        if off < 0 or off + 30 > archive.start_dir:
                            fail("bad_type")
                        sig, _v, lf, lm, _t, _d, _c, _cs, _us, lnl, lel = struct.unpack_from("<4sHHHHHIIIHH", data, off)
                        if (sig != b"PK\x03\x04" or (lf & 1) or lf != m.flag_bits or lm != m.compress_type
                                or off + 30 + lnl + lel + m.compress_size > archive.start_dir):
                            fail("bad_type")
                        try:
                            ln = data[off + 30:off + 30 + lnl].decode("utf-8" if (lf & 0x800) else "cp437")
                        except UnicodeDecodeError:
                            fail("bad_type")
                        if ln != fn:
                            fail("bad_type")
            except (zipfile.BadZipFile, OSError, EOFError, struct.error):
                fail("bad_type")
    else:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            fail("bad_text")
        if chr(0) in text:
            fail("bad_text")
    # Sanitize the stem on its own (same character rule as the server) and always reattach the
    # extension, so long or punctuation-only names keep their type: at most 120 characters.
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", leaf[: len(leaf) - len(ext) - 1]).strip("._")
    stem = stem[: 120 - len(ext) - 1].rstrip("._") or "upload"
    name = stem + "." + ext
    emit({"ok": True, "name": name, "mime": MIME[ext], "size": len(data),
          "data_b64": base64.b64encode(data).decode("ascii")}, 0)


main()
`;

const REASONS = Object.freeze(Object.assign(Object.create(null), {
  type: "Use PNG, JPG, WebP, HEIC, MD, TXT, CSV, JSON, PDF, DOCX, XLSX or PPTX.",
  symlink: "Symlinks can't be attached — pick the file itself.",
  not_file: "Only regular files can be attached.",
  too_large: "Each attachment must be 10 MiB or smaller.",
  bad_type: "That file's contents don't match its type.",
  bad_text: "Text attachments must be UTF-8.",
  empty: "That file is empty.",
  missing: "That file could not be found.",
  unreadable: "That file could not be read.",
}));

export function attachmentExt(path) {
  const leaf = String(path || "").split(/[\\/]/).pop() || "";
  const dot = leaf.lastIndexOf(".");
  return dot > 0 ? leaf.slice(dot + 1).toLowerCase() : "";
}

/** Cheap checks before any process runs: absolute path, no control chars, allowed extension. */
export function precheckAttachmentPath(path) {
  const p = String(path ?? "");
  if (!p || p.length > 4096 || CONTROL_RE.test(p) || !(p.startsWith("/") || /^[A-Za-z]:[\\/]/.test(p))) {
    return { ok: false, error: "That path can't be attached." };
  }
  if (!Object.prototype.hasOwnProperty.call(ATTACHMENT_MIME, attachmentExt(p))) return { ok: false, error: REASONS.type };
  return { ok: true };
}

export function formatBytes(n) {
  const b = Math.max(0, Number(n) || 0);
  if (b < 1024) return `${b} B`;
  if (b < 1024 * 1024) return `${Math.round(b / 102.4) / 10} KB`;
  return `${Math.round(b / (1024 * 104.8576)) / 10} MB`;
}

/** Run the descriptor-safe reader. Resolves { ok, file } or { ok: false, error }. */
export async function readAttachment(path) {
  const pre = precheckAttachmentPath(path);
  if (!pre.ok) return pre;
  const r = await herdr.exec("python3", ["-c", PY_READ_ATTACHMENT, String(path), String(MAX_ATTACHMENT_BYTES)], { timeout: 30000 }).catch(() => null);
  let out = null;
  try {
    out = JSON.parse(String(r?.stdout || "").trim() || "null");
  } catch {
    out = null;
  }
  if (!out || typeof out !== "object") return { ok: false, error: "That file could not be read." };
  if (out.ok !== true) {
    const key = typeof out.error === "string" ? out.error : "";
    return { ok: false, error: Object.prototype.hasOwnProperty.call(REASONS, key) ? REASONS[key] : "That file could not be attached." };
  }
  const ext = attachmentExt(out.name);
  const mime = Object.prototype.hasOwnProperty.call(ATTACHMENT_MIME, ext) ? ATTACHMENT_MIME[ext] : "";
  if (!mime || mime !== out.mime || typeof out.data_b64 !== "string" || !Number.isInteger(out.size) || out.size > MAX_ATTACHMENT_BYTES) {
    return { ok: false, error: "That file could not be attached." };
  }
  return { ok: true, file: { name: String(out.name), mime, size: out.size, data_b64: out.data_b64, isImage: mime.startsWith("image/") } };
}

/** The wire shape the server reads (identical to static/js/api.js). */
export function attachmentPayload(list) {
  return (Array.isArray(list) ? list : [])
    .filter((a) => a && typeof a === "object" && typeof a.data_b64 === "string" && a.data_b64)
    .map((a) => ({ name: String(a.name || ""), mime: String(a.mime || ""), data_b64: a.data_b64 }));
}

/**
 * One composer's attachments. Cleared only after the server accepts the POST
 * (callers call clear() from their success path); errors and 409s keep everything.
 */
export class AttachmentSet {
  constructor() {
    this.files = [];
    this.busy = false;
    this.error = "";
  }

  get count() {
    return this.files.length;
  }

  encodedBytes() {
    return this.files.reduce((sum, f) => sum + f.data_b64.length + f.name.length + 64, 0);
  }

  remove(i) {
    if (i >= 0 && i < this.files.length) this.files.splice(i, 1);
    this.error = "";
  }

  clear() {
    this.files = [];
    this.error = "";
  }

  snapshot() {
    return this.files.map((f) => ({ ...f }));
  }

  restore(list) {
    this.files = (Array.isArray(list) ? list : []).slice(0, MAX_ATTACHMENTS).map((f) => ({ ...f }));
    this.error = "";
  }

  payload() {
    return attachmentPayload(this.files);
  }

  /** Validate and encode paths one by one; stops at the 4-file and 20 MiB decoded limits. */
  addPaths(paths) {
    const list = Array.isArray(paths) ? paths.slice() : [];
    const pending = (this.pending || Promise.resolve()).then(() => this._addPaths(list));
    this.pending = pending.catch(() => {});
    return pending;
  }

  async _addPaths(paths) {
    const list = (Array.isArray(paths) ? paths : []).map((p) => String(p ?? "")).filter(Boolean);
    if (!list.length) return 0;
    this.busy = true;
    this.error = "";
    let added = 0;
    try {
      for (const p of list) {
        if (this.files.length >= MAX_ATTACHMENTS) {
          this.error = `At most ${MAX_ATTACHMENTS} attachments per message.`;
          break;
        }
        const res = await readAttachment(p);
        if (!res.ok) {
          this.error = res.error;
          continue;
        }
        const next = this.encodedBytes() + res.file.data_b64.length + res.file.name.length + 64;
        if (this.files.reduce((n, f) => n + f.size, 0) + res.file.size > MAX_TOTAL_ATTACHMENT_BYTES || next > MAX_UPLOAD_BODY_BYTES - BODY_RESERVE_BYTES) {
          this.error = "Attachments exceed 20 MiB total limit.";
          continue;
        }
        this.files.push(res.file);
        added += 1;
      }
    } finally {
      this.busy = false;
    }
    return added;
  }
}

/** "Attach" button: the system picker (here only), then the reader. Handler-only. */
export function pickAttachments(v, set, cx) {
  if (!set || set.busy || typeof herdr.pickFiles !== "function") return;
  cx.spawn(async (cx) => {
    let paths = null;
    try {
      paths = await herdr.pickFiles({ prompt: "Attach to Steer", multiple: true });
    } catch {
      set.error = "The file picker failed.";
    }
    if (v.closed) return;
    if (Array.isArray(paths) && paths.length) {
      cx.notify();
      await set.addPaths(paths);
    }
    if (!v.closed) cx.notify();
  });
}

/** `.on_drop((event, cx) => ...)`: external files arrive as event.paths. Handler-only. */
export function dropAttachments(v, set, event, cx) {
  const paths = Array.isArray(event?.paths) ? event.paths : [];
  if (!set || !paths.length) return;
  if (cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
  cx.spawn(async (cx) => {
    await set.addPaths(paths);
    if (!v.closed) cx.notify();
  });
}

/** Make a composer a drop target when this build supports .on_drop. */
export function withDropTarget(el, v, set) {
  if (!el || !set || typeof el.on_drop !== "function") return el;
  return el.on_drop((event, cx) => dropAttachments(v, set, event, cx));
}

/** Removable chips (name · size · ×) plus the Attach button. Pure: reads the set only. */
export function renderAttachmentBar(v, t, set, idPrefix) {
  const ts = typeScale();
  const row = h_flex().id(`${idPrefix}-attachments`).w_full().flex_wrap().gap(5).items_center();
  (set?.files || []).forEach((f, i) => {
    row.child(
      h_flex()
        .id(`${idPrefix}-att-${i}`)
        .gap(5)
        .items_center()
        .px(7)
        .py(2)
        .rounded(6)
        .bg(t.raised)
        .border_1()
        .border_color(t.border)
        .child(iconEl(f.isImage ? "image" : "copy", 11, t.muted))
        .child(div().text_size(ts.sub).text_color(t.foreground).truncate().max_w(160).child(f.name))
        .child(div().text_size(ts.pill).text_color(t.dim || t.muted).child(`${attachmentExt(f.name).toUpperCase()} · ${formatBytes(f.size)}`))
        .child(
          h_flex()
            .id(`${idPrefix}-att-rm-${i}`)
            .cursor_pointer()
            .on_click((_e, cx) => {
              if (cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
              set.remove(i);
              cx.notify();
            })
            .child(iconEl("x", 10, t.muted)),
        ),
    );
  });
  row.child(
    actionButton(t, {
      id: `${idPrefix}-attach`,
      label: set?.busy ? "Reading…" : "Attach",
      icon: "image",
      variant: "subtle",
      disabled: Boolean(set?.busy) || (set?.count || 0) >= MAX_ATTACHMENTS,
      onClick: (_e, cx) => pickAttachments(v, set, cx),
    }),
  );
  if (set?.error) row.child(div().text_size(ts.pill).text_color(t.blocked || t.accent).child(set.error));
  else if (!set?.count) row.child(div().text_size(ts.pill).text_color(t.dim || t.muted).child("or drop files here"));
  return row;
}
