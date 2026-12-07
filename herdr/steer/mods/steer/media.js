// Authenticated `/media/` previews for Herdr Desktop (Slice 3).
//
// - PY_MEDIA is a descriptor-safe python3 helper run via exec("python3", ["-c", PY_MEDIA, ...]).
//   It resolves the origin-bound bearer token itself (OS keyring, else the verified 0600
//   per-origin token file, else an explicit origin-matched token_file), so the token never
//   appears in argv, env, shared() or overlay props. It fetches GET <base>/media/<item>/<idx>
//   with ProxyHandler({}) + a no-redirect handler, caps the body at 8 MiB, sniffs magic bytes
//   against the Content-Type, admits only static SVG, and writes 0600 files atomically into
//   verified 0700 `${appHome()}/data/steer/media/<origin-hash>/`, then LRU-prunes the folder.
//   A 401/403 purges the origin's cache before reporting.
// - MediaCache dedupes in-flight downloads per (origin, item, idx) and is driven only from
//   handlers (openDetail / selectIndex / refresh): render() never fetches or mutates.
// - renderMediaGallery draws the Detail strip: image thumbs (`i / N` badge, click -> Lightbox)
//   and attachment cards for diagrams, videos and images GPUI cannot show (`Open in browser ↗`).

import * as kit from "gpui-kit";
import { div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { appHome, checking, exec } from "herdr";
import { accountKeyForUrl, detectPlatform, expandHomePath, sha256Hex, validateServerUrl } from "./auth.js";
import { SAFE_MEDIA_PATH_RE, isSafeMediaPath, openLightbox } from "./lightbox.js";
import { actionButton, iconEl, pill, safeHttpUrl, tint, typeScale } from "./ui.js";

export const MEDIA_MAX_BYTES = 8 * 1024 * 1024;
export const MEDIA_MAX_FILES = 64;
export const MEDIA_MAX_TOTAL_BYTES = 64 * 1024 * 1024;
export const MEDIA_MAX_ENTRIES = 32;
export const MEDIA_CACHE_ROOT = "data/steer/media";
export const MEDIA_FETCH_TIMEOUT_MS = 30000;
export { SAFE_MEDIA_PATH_RE, isSafeMediaPath };

const MEDIA_URL_RE = /^\/media\/([0-9]{1,10})\/([0-9]{1,10})$/;
const ORIGIN_HASH_RE = /^[0-9a-f]{24}$/;
const MEDIA_TYPES = new Set(["image", "diagram", "video"]);

/** Exit codes PY_MEDIA reports (stdout also carries {"ok": false, "error": <reason>}). */
export const MEDIA_EXIT = Object.freeze({
  ok: 0, invalid: 2, network: 40, auth: 41, no_token: 42, redirect: 43, http: 44, too_large: 45, bad_type: 46, unsafe_cache: 47, purged: 48,
});

export const PY_MEDIA = String.raw`
import fcntl, hashlib, json, os, re, secrets, stat, subprocess, sys, time
import urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET

MAX_BYTES = 8 * 1024 * 1024
MAX_FILES = 64
MAX_TOTAL = 64 * 1024 * 1024
CHUNK = 65536
ID_RE = re.compile(r"^[0-9]{1,10}$")
HASH_RE = re.compile(r"^[0-9a-f]{24}$")
ACCT_RE = re.compile(r"^[a-z0-9_.-]{1,160}$")
CTYPES = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif", "image/svg+xml": "svg"}
RASTER = ("png", "jpg", "webp", "gif")
LOOPBACK = ("127.0.0.1", "localhost", "::1")
KEYRING_SERVICE = "herdr-steer"
BAD_TOKEN_CHARS = set(" \t\r\n\"'" + chr(92) + chr(96))
EUID = os.geteuid()
DFLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
RFLAGS = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
WFLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
LFLAGS = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
ROOT_SEGS = ("data", "steer", "media")
EPOCH = ".epoch"
LOCK = ".lock"
SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
XML_NS = "http://www.w3.org/XML/1998/namespace"
ATTR_NS = ("", SVG_NS, XLINK_NS, XML_NS)
SVG_TAGS = frozenset(("svg", "g", "defs", "title", "desc", "path", "rect", "circle", "ellipse", "line", "polyline",
                      "polygon", "text", "tspan", "linearGradient", "radialGradient", "stop", "clipPath", "mask",
                      "pattern", "marker", "symbol"))
REF_ATTRS = frozenset(("href", "src", "data"))
BAD_SCHEMES = ("javascript:", "vbscript:", "data:", "http:", "https:", "file:")
BAD_STYLE = ("url(", "expression", "@import", "javascript:", "data:", chr(92))
FRAG_RE = re.compile(r"^#[A-Za-z0-9_-]+$")
CSS_URL_RE = re.compile(r"url\(([^)]*)\)")


class Fail(Exception):
    def __init__(self, reason, code):
        Exception.__init__(self, reason)
        self.reason = reason
        self.code = code


def emit(obj, code):
    sys.stdout.write(json.dumps(obj))
    sys.stdout.flush()
    sys.exit(code)


def canonical_origin(base):
    if not base or len(base) > 2048 or any(ord(c) < 33 or ord(c) == 127 for c in base):
        return None
    try:
        u = urllib.parse.urlsplit(base)
        port = u.port
    except ValueError:
        return None
    scheme = (u.scheme or "").lower()
    host = (u.hostname or "").lower()
    if u.username or u.password or u.query or u.fragment or not host:
        return None
    if scheme == "http":
        if host not in LOOPBACK:
            return None
    elif scheme != "https":
        return None
    port = port or (443 if scheme == "https" else 80)
    hostpart = "[" + host + "]" if ":" in host else host
    return scheme + "://" + hostpart + ":" + str(port)


def check_dir(fd, mask):
    st = os.fstat(fd)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != EUID or (st.st_mode & mask) != 0:
        raise Fail("unsafe_cache", 47)


def open_chain(app_home, segs, create):
    base = os.path.abspath(app_home)
    if create:
        os.makedirs(base, mode=0o700, exist_ok=True)
    try:
        cur = os.open(base, DFLAGS)
    except OSError:
        raise Fail("unsafe_cache", 47)
    try:
        check_dir(cur, 0o022)
        for i, seg in enumerate(segs):
            if create:
                try:
                    os.mkdir(seg, 0o700, dir_fd=cur)
                except FileExistsError:
                    pass
            try:
                nxt = os.open(seg, DFLAGS, dir_fd=cur)
            except OSError:
                raise Fail("unsafe_cache", 47)
            os.close(cur)
            cur = nxt
            check_dir(cur, 0o022 if i == 0 else 0o077)
        return cur
    except BaseException:
        os.close(cur)
        raise


def clean_token(raw):
    try:
        tok = raw.decode("utf-8").strip() if isinstance(raw, bytes) else str(raw).strip()
    except UnicodeDecodeError:
        return None
    if not tok or len(tok) > 1024:
        return None
    if any(ord(c) < 32 or ord(c) == 127 or c in BAD_TOKEN_CHARS for c in tok):
        return None
    return tok


def read_token_at(dfd, leaf, file_mask):
    try:
        fd = os.open(leaf, RFLAGS, dir_fd=dfd)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != EUID or (st.st_mode & file_mask) != 0 or st.st_size > 4096:
            return None
        raw = os.read(fd, 4097)
        if len(raw) > 4096:
            return None
        return clean_token(raw)
    finally:
        os.close(fd)


def keyring_token(platform, acct):
    if platform == "linux":
        argv = ["secret-tool", "lookup", "service", KEYRING_SERVICE, "account", acct]
    elif platform == "macos":
        argv = ["security", "find-generic-password", "-s", KEYRING_SERVICE, "-a", acct, "-w"]
    else:
        return None
    try:
        r = subprocess.run(argv, capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return clean_token(r.stdout) if r.returncode == 0 else None


def origin_file_token(app_home, acct):
    try:
        dfd = open_chain(app_home, ("data", "steer", "tokens"), False)
    except Fail:
        return None
    try:
        return read_token_at(dfd, acct + ".token", 0o077)
    finally:
        os.close(dfd)


def explicit_file_token(path):
    if not path or not os.path.isabs(path):
        return None
    parent, leaf = os.path.split(path)
    if not leaf or leaf in (".", ".."):
        return None
    try:
        dfd = os.open(parent, DFLAGS)
    except OSError:
        return None
    try:
        st = os.fstat(dfd)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != EUID or (st.st_mode & 0o022) != 0:
            return None
        return read_token_at(dfd, leaf, 0o077)
    finally:
        os.close(dfd)


def resolve_token(app_home, acct, platform, demo, loopback, token_file):
    if demo and loopback:
        return None
    tok = keyring_token(platform, acct) if acct else None
    if not tok and acct:
        tok = origin_file_token(app_home, acct)
    if not tok and token_file:
        tok = explicit_file_token(token_file)
    if not tok:
        raise Fail("no_token", 42)
    return tok


def looks_svg(data):
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if text.startswith(chr(0xFEFF)):
        text = text[1:]
    if chr(0) in text:
        return None
    low = text.lower()
    if re.match(r"^(\s*<\?xml[^>]*\?>)?(\s*<!--.*?-->)*\s*<svg[\s>]", low, re.S):
        return low
    return None


def split_name(name):
    if name.startswith("{"):
        ns, _, local = name[1:].partition("}")
        return ns, local
    return "", name


def squash(value):
    return "".join(c for c in value if ord(c) > 32).lower()


def clean_attr(name, value):
    ns, local = split_name(name)
    if ns not in ATTR_NS:
        return False
    low = local.lower()
    flat = squash(value)
    if low.startswith("on"):
        return False
    if any(b in flat for b in BAD_SCHEMES):
        return False
    if low in REF_ATTRS and not FRAG_RE.match(value.strip()):
        return False
    if low == "style" and any(b in flat for b in BAD_STYLE):
        return False
    for m in CSS_URL_RE.finditer(flat):
        ref = m.group(1).strip().strip(chr(34) + chr(39))
        if not FRAG_RE.match(ref):
            return False
    return True


def clean_svg(data):
    """Parsed allowlist for static SVG. Returns re-serialized bytes, or None when unsafe.

    Attribute checks run on parser-decoded values, so character references such as
    &#106;avascript: are caught. Declarations, processing instructions, CDATA and every
    element or namespace outside the static-vector allowlist are refused.
    """
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if text.startswith(chr(0xFEFF)):
        text = text[1:]
    if chr(0) in text:
        return None
    decl = re.match(r"^\s*<\?xml\s[^<>?]*\?>", text)
    body = text[decl.end():] if decl else text
    if "<?" in body or re.search(r"<!(?!--)", body):
        return None
    try:
        root = ET.fromstring(body)
    except (ET.ParseError, ValueError):
        return None
    if split_name(root.tag) not in (("", "svg"), (SVG_NS, "svg")):
        return None
    for el in root.iter():
        if not isinstance(el.tag, str):
            return None
        ns, local = split_name(el.tag)
        if ns not in ("", SVG_NS) or local not in SVG_TAGS:
            return None
        for name, value in el.attrib.items():
            if not clean_attr(name, value):
                return None
        el.tag = "{" + SVG_NS + "}" + local
    ET.register_namespace("", SVG_NS)
    ET.register_namespace("xlink", XLINK_NS)
    out = ET.tostring(root, encoding="utf-8")
    if not out.startswith(b"<svg") or len(out) > MAX_BYTES:
        return None
    return out


def sniff(data):
    if data.startswith(bytes.fromhex("89504e470d0a1a0a")):
        return "png"
    if data[:3] == bytes.fromhex("ffd8ff"):
        return "jpg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if looks_svg(data) is not None:
        return "svg"
    return None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def lock_root(root):
    """Exclusive flock on data/steer/media/.lock (verified 0600 regular file owned by us)."""
    try:
        fd = os.open(LOCK, LFLAGS, 0o600, dir_fd=root)
    except OSError:
        raise Fail("unsafe_cache", 47)
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_uid != EUID or (st.st_mode & 0o077) != 0:
        os.close(fd)
        raise Fail("unsafe_cache", 47)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


def unlock_root(fd):
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def read_epoch(root):
    try:
        fd = os.open(EPOCH, RFLAGS, dir_fd=root)
    except FileNotFoundError:
        return 0
    except OSError:
        raise Fail("unsafe_cache", 47)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != EUID or (st.st_mode & 0o077) != 0:
            raise Fail("unsafe_cache", 47)
        raw = os.read(fd, 64).strip()
    finally:
        os.close(fd)
    if not raw.isdigit() or len(raw) > 18:
        raise Fail("unsafe_cache", 47)
    return int(raw)


def bump_epoch(root):
    """Caller holds the lock. Atomically replace .epoch with epoch + 1."""
    nxt = read_epoch(root) + 1
    tmp = ".epoch-tmp-" + secrets.token_hex(8)
    fd = os.open(tmp, WFLAGS, 0o600, dir_fd=root)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, str(nxt).encode("ascii"))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, EPOCH, src_dir_fd=root, dst_dir_fd=root)
    return nxt


def current_epoch(app_home):
    """Epoch seen BEFORE a download starts; store() refuses to commit if a purge bumped it."""
    root = open_chain(app_home, ROOT_SEGS, True)
    try:
        lk = lock_root(root)
        try:
            return read_epoch(root)
        finally:
            unlock_root(lk)
    finally:
        os.close(root)


def purge_entry(parent, name):
    try:
        st = os.lstat(name, dir_fd=parent)
    except FileNotFoundError:
        return 0
    if not stat.S_ISDIR(st.st_mode):
        os.unlink(name, dir_fd=parent)
        return 1
    removed = 0
    dfd = os.open(name, DFLAGS, dir_fd=parent)
    try:
        for leaf in os.listdir(dfd):
            try:
                lst = os.lstat(leaf, dir_fd=dfd)
            except FileNotFoundError:
                continue
            if stat.S_ISDIR(lst.st_mode):
                continue
            os.unlink(leaf, dir_fd=dfd)
            removed += 1
    finally:
        os.close(dfd)
    try:
        os.rmdir(name, dir_fd=parent)
    except OSError:
        pass
    return removed


def purge(app_home, ohash):
    """Lock, bump .epoch (fencing every in-flight fetch), then remove the origin's files."""
    parent = open_chain(app_home, ROOT_SEGS, True)
    try:
        lk = lock_root(parent)
        try:
            bump_epoch(parent)
            names = [n for n in os.listdir(parent) if HASH_RE.match(n)] if ohash is None else [ohash]
            return sum(purge_entry(parent, n) for n in names)
        finally:
            unlock_root(lk)
    finally:
        os.close(parent)


def prune(dfd, keep):
    now = time.time()
    entries = []
    for name in os.listdir(dfd):
        try:
            st = os.lstat(name, dir_fd=dfd)
        except FileNotFoundError:
            continue
        if name.startswith(".tmp-"):
            if now - st.st_mtime > 600 and not stat.S_ISDIR(st.st_mode):
                os.unlink(name, dir_fd=dfd)
            continue
        if stat.S_ISLNK(st.st_mode):
            os.unlink(name, dir_fd=dfd)
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        entries.append((st.st_mtime, name, st.st_size))
    entries.sort()
    count = len(entries)
    total = sum(e[2] for e in entries)
    removed = 0
    for _mtime, name, size in entries:
        if count <= MAX_FILES and total <= MAX_TOTAL:
            break
        if name == keep:
            continue
        os.unlink(name, dir_fd=dfd)
        count -= 1
        total -= size
        removed += 1
    return removed


def open_origin_dir(root, ohash):
    try:
        os.mkdir(ohash, 0o700, dir_fd=root)
    except FileExistsError:
        pass
    try:
        dfd = os.open(ohash, DFLAGS, dir_fd=root)
    except OSError:
        raise Fail("unsafe_cache", 47)
    try:
        check_dir(dfd, 0o077)
    except BaseException:
        os.close(dfd)
        raise
    return dfd


def store(app_home, ohash, item_id, idx, ext, data, epoch):
    """Commit under the exclusive purge lock, held from the epoch check through os.replace().

    The epoch is re-checked BEFORE the origin folder or any temporary file is created, and the
    lock stays held while the file is written, fsynced and renamed, so a purge can never run
    between the check and the commit, and a request fenced by a purge never touches disk.
    """
    root = open_chain(app_home, ROOT_SEGS, True)
    lk = None
    dfd = None
    tmp = None
    try:
        lk = lock_root(root)
        if read_epoch(root) != epoch:
            raise Fail("purged", 48)
        dfd = open_origin_dir(root, ohash)
        stem = item_id + "-" + idx + "."
        leaf = stem + ext
        for name in os.listdir(dfd):
            if not name.startswith(stem):
                continue
            st = os.lstat(name, dir_fd=dfd)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode) or st.st_uid != EUID:
                raise Fail("unsafe_cache", 47)
        tmp = ".tmp-" + secrets.token_hex(8)
        wfd = os.open(tmp, WFLAGS, 0o600, dir_fd=dfd)
        try:
            os.fchmod(wfd, 0o600)
            view = memoryview(data)
            done = 0
            while done < len(view):
                done += os.write(wfd, view[done:])
            os.fsync(wfd)
        finally:
            os.close(wfd)
        for name in os.listdir(dfd):
            if name.startswith(stem) and name != leaf:
                os.unlink(name, dir_fd=dfd)
        try:
            st = os.lstat(leaf, dir_fd=dfd)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                raise Fail("unsafe_cache", 47)
        except FileNotFoundError:
            pass
        os.replace(tmp, leaf, src_dir_fd=dfd, dst_dir_fd=dfd)
        tmp = None
        pruned = prune(dfd, leaf)
        return leaf, pruned
    finally:
        if tmp is not None and dfd is not None:
            try:
                os.unlink(tmp, dir_fd=dfd)
            except OSError:
                pass
        if dfd is not None:
            os.close(dfd)
        if lk is not None:
            unlock_root(lk)
        os.close(root)


def fetch(args):
    if len(args) != 10:
        raise Fail("invalid", 2)
    app_home, base, canon, ohash, item_id, idx, acct, platform, demo, token_file = args
    if not ID_RE.match(item_id) or not ID_RE.match(idx) or not HASH_RE.match(ohash):
        raise Fail("invalid", 2)
    if platform not in ("linux", "macos", "none") or demo not in ("0", "1"):
        raise Fail("invalid", 2)
    if not os.path.isabs(app_home):
        raise Fail("invalid", 2)
    real = canonical_origin(base)
    if real is None or real != canon:
        raise Fail("invalid", 2)
    if hashlib.sha256(canon.encode("utf-8")).hexdigest()[:24] != ohash:
        raise Fail("invalid", 2)
    if acct and (not ACCT_RE.match(acct) or not acct.endswith("_" + hashlib.sha256(canon.encode("utf-8")).hexdigest()[:16])):
        raise Fail("invalid", 2)
    loopback = (urllib.parse.urlsplit(base).hostname or "").lower() in LOOPBACK
    # Capture the purge epoch BEFORE any credential lookup: a purge (401, Sign out, origin
    # switch) that runs during token lookup or the request then fences this fetch out.
    epoch = current_epoch(app_home)
    token = resolve_token(app_home, acct, platform, demo == "1", loopback, token_file)
    url = base.rstrip("/") + "/media/" + item_id + "/" + idx
    req = urllib.request.Request(url, method="GET", headers={
        "Accept": "image/png, image/jpeg, image/webp, image/gif, image/svg+xml",
        "User-Agent": "herdr-steer-media/1",
    })
    if token:
        req.add_header("Authorization", "Bearer " + token)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        resp = opener.open(req, timeout=20)
    except urllib.error.HTTPError as err:
        code = err.code
        err.close()
        if code in (401, 403):
            try:
                purge(app_home, ohash)
            except (OSError, Fail):
                pass
            raise Fail("auth", 41)
        if 300 <= code < 400:
            raise Fail("redirect", 43)
        raise Fail("http_" + str(code), 44)
    except (urllib.error.URLError, OSError, ValueError):
        raise Fail("network", 40)
    try:
        if resp.status != 200:
            raise Fail("http_" + str(resp.status), 44)
        clen = resp.headers.get("Content-Length")
        if clen is not None and (not clen.strip().isdigit() or int(clen.strip()) > MAX_BYTES):
            raise Fail("too_large", 45)
        ctype = resp.headers.get_content_type()
        buf = bytearray()
        while True:
            chunk = resp.read(CHUNK)
            if not chunk:
                break
            buf.extend(chunk)
            if len(buf) > MAX_BYTES:
                raise Fail("too_large", 45)
    except (OSError, ValueError):
        raise Fail("network", 40)
    finally:
        resp.close()
    data = bytes(buf)
    kind = sniff(data)
    if kind is None:
        raise Fail("bad_type", 46)
    declared = CTYPES.get(ctype)
    if declared != kind and not (ctype == "application/octet-stream" and kind in RASTER):
        raise Fail("bad_type", 46)
    if kind == "svg":
        data = clean_svg(data)
        if data is None:
            raise Fail("unsafe_svg", 46)
    leaf, pruned = store(app_home, ohash, item_id, idx, kind, data, epoch)
    return {"ok": True, "path": "data/steer/media/" + ohash + "/" + leaf, "ext": kind, "bytes": len(data), "pruned": pruned}


def main():
    args = sys.argv[1:]
    mode = args[0] if args else ""
    try:
        if mode == "fetch":
            emit(fetch(args[1:]), 0)
        if mode == "purge-origin" and len(args) == 3 and os.path.isabs(args[1]) and HASH_RE.match(args[2]):
            emit({"ok": True, "removed": purge(args[1], args[2])}, 0)
        if mode == "purge-all" and len(args) == 2 and os.path.isabs(args[1]):
            emit({"ok": True, "removed": purge(args[1], None)}, 0)
        raise Fail("invalid", 2)
    except Fail as f:
        emit({"ok": False, "error": f.reason}, f.code)
    except OSError:
        emit({"ok": False, "error": "unsafe_cache"}, 47)


main()
`;

function own(obj, key) {
  return Boolean(obj) && typeof obj === "object" && Object.prototype.hasOwnProperty.call(obj, key);
}

/** Origin binding for the media cache: normalized base URL, canonical origin, 24-hex origin hash. */
export function mediaOrigin(config) {
  const v = validateServerUrl(config?.url);
  if (!v.ok) return null;
  return {
    base: v.url,
    canonical: v.canonicalOrigin,
    hash: sha256Hex(v.canonicalOrigin).slice(0, 24),
    acct: accountKeyForUrl(v.url) || "",
    loopback: v.isLoopback,
  };
}

export function mediaCacheDir(hash) {
  return ORIGIN_HASH_RE.test(String(hash || "")) ? `${MEDIA_CACHE_ROOT}/${hash}` : null;
}

export function parseMediaUrl(url) {
  const m = MEDIA_URL_RE.exec(String(url ?? ""));
  return m ? { itemId: m[1], idx: m[2] } : null;
}

/** The item's `media_items[]` as validated gallery entries (bounded, prototype-safe). */
export function mediaEntries(item) {
  const raw = own(item, "media_items") && Array.isArray(item.media_items) ? item.media_items : [];
  const out = [];
  for (const m of raw.slice(0, MEDIA_MAX_ENTRIES)) {
    if (!m || typeof m !== "object" || !own(m, "url")) continue;
    const parsed = parseMediaUrl(m.url);
    if (!parsed) continue;
    const type = own(m, "type") && MEDIA_TYPES.has(m.type) ? m.type : "image";
    out.push({ n: out.length, itemId: parsed.itemId, idx: Number(parsed.idx), type, svg: m.svg === true, url: `/media/${parsed.itemId}/${parsed.idx}` });
  }
  return out;
}

export function hasImageMedia(item) {
  return mediaEntries(item).some((e) => e.type === "image");
}

/** `Open in browser ↗` target: strictly http(s), same origin as the configured server. */
export function mediaBrowserUrl(config, entry) {
  const o = mediaOrigin(config);
  if (!o || !entry || !parseMediaUrl(entry.url)) return "";
  return safeHttpUrl(`${o.base}${entry.url}`);
}

function platformArg() {
  const p = detectPlatform();
  return p === "linux" || p === "macos" ? p : "none";
}

/** argv for one fetch: paths, origin, ids and the keyring account only — never a token. */
export function mediaFetchArgv(config, origin, entry) {
  const tokenFile = config?.token_file && config?.token_origin === origin.canonical ? expandHomePath(config.token_file) : "";
  return [
    "-c", PY_MEDIA, "fetch", appHome(), origin.base, origin.canonical, origin.hash,
    String(entry.itemId), String(entry.idx), origin.acct, platformArg(), config?.demo && origin.loopback ? "1" : "0", tokenFile,
  ];
}

function parseHelperOutput(r) {
  let out = null;
  try {
    out = JSON.parse(String(r?.stdout || "").trim() || "null");
  } catch {
    out = null;
  }
  if (!out || typeof out !== "object") return { ok: false, error: r ? "helper" : "exec" };
  if (out.ok === true && isSafeMediaPath(out.path)) return { ok: true, path: out.path, bytes: Number(out.bytes) || 0 };
  return { ok: false, error: typeof out.error === "string" ? out.error.slice(0, 40) : "helper" };
}

export async function runMediaFetch(config, origin, entry) {
  const r = await exec("python3", mediaFetchArgv(config, origin, entry), { timeout: MEDIA_FETCH_TIMEOUT_MS }).catch(() => null);
  return parseHelperOutput(r);
}

/** Remove every cached file for one origin (401, sign-out, origin switch). */
export async function purgeOriginCache(configOrUrl) {
  const o = mediaOrigin(typeof configOrUrl === "string" ? { url: configOrUrl } : configOrUrl);
  if (!o) return false;
  const r = await exec("python3", ["-c", PY_MEDIA, "purge-origin", appHome(), o.hash]).catch(() => null);
  return r?.code === 0;
}

export async function purgeAllMediaCaches() {
  const r = await exec("python3", ["-c", PY_MEDIA, "purge-all", appHome()]).catch(() => null);
  return r?.code === 0;
}

const UNSUPPORTED = new Set(["bad_type", "unsafe_svg", "too_large", "http_404", "http_415"]);

/**
 * Per-view media cache coordinator. All entry points run from handlers; render() only reads.
 */
export class MediaCache {
  constructor() {
    this.entries = Object.create(null);
    this.inflight = Object.create(null);
    this.originHash = "";
    this.gen = 0;
    this.pendingLightbox = null;
  }

  key(origin, entry) {
    return `${origin.hash}:${entry.itemId}:${entry.idx}`;
  }

  /** Pure read for render(). */
  lookup(config, entry) {
    const o = mediaOrigin(config);
    if (!o || o.hash !== this.originHash) return null;
    const k = this.key(o, entry);
    return Object.prototype.hasOwnProperty.call(this.entries, k) ? this.entries[k] : null;
  }

  /** Forget in-memory state (the disk purge is separate). Late fetches of an older gen are dropped. */
  forget() {
    this.entries = Object.create(null);
    this.inflight = Object.create(null);
    this.pendingLightbox = null;
    this.gen += 1;
  }

  /** Kick downloads for an item's image attachments. Handler-only (openDetail, selectIndex, refresh). */
  ensureItem(v, item, cx) {
    if (checking() || !item || !v?.config) return;
    const o = mediaOrigin(v.config);
    if (!o) return;
    if (o.hash !== this.originHash) {
      this.forget();
      this.originHash = o.hash;
    }
    const rev = Number.isInteger(item.revision_count) ? item.revision_count : 0;
    for (const e of mediaEntries(item)) {
      if (e.type === "image") this.fetchOne(v, o, e, rev, item.code, cx);
    }
  }

  fetchOne(v, origin, entry, rev, code, cx) {
    const k = this.key(origin, entry);
    const cur = Object.prototype.hasOwnProperty.call(this.entries, k) ? this.entries[k] : null;
    if (Object.prototype.hasOwnProperty.call(this.inflight, k)) return this.inflight[k];
    if (cur && cur.rev === rev && cur.state !== "error") return null;
    const gen = this.gen;
    this.entries[k] = { state: "loading", rev, path: cur?.path || "", error: "" };
    const p = runMediaFetch(v.config, origin, entry);
    this.inflight[k] = p;
    cx.spawn(async (cx) => {
      const res = await p;
      if (gen !== this.gen) return;
      delete this.inflight[k];
      if (v.closed) return;
      if (res.ok) {
        this.entries[k] = { state: "ready", rev, path: res.path, error: "" };
      } else {
        this.entries[k] = { state: UNSUPPORTED.has(res.error) ? "unsupported" : "error", rev, path: "", error: res.error };
        if (res.error === "auth") {
          this.forget();
          v.handleMediaAuth?.(cx);
          cx.notify();
          return;
        }
      }
      this.maybeOpenPending(v, code, cx);
      cx.notify();
    });
    return p;
  }

  /** Space pressed before the thumbs were cached: open once the first image of that card lands. */
  maybeOpenPending(v, code, cx) {
    const pend = this.pendingLightbox;
    if (!pend || pend.code !== code) return;
    const item = v.detailItem?.code === code ? v.detailItem : v.findLocalItem?.(code);
    if (!item) return;
    if (pend.exact) {
      // A thumb click waits for that exact image; it never opens a different one.
      const entry = mediaEntries(item).find((e) => e.idx === pend.idx);
      const st = entry ? this.lookup(v.config, entry) : null;
      if (!st || st.state === "loading") return;
      this.pendingLightbox = null;
      if (st.state === "ready") openLightboxForItem(v, item, pend.idx, cx, { queue: false });
      return;
    }
    if (openLightboxForItem(v, item, pend.idx, cx, { queue: false })) this.pendingLightbox = null;
  }
}

/**
 * Thumb click: open the Lightbox at exactly that image. If it is not cached (still loading, or a
 * download failed), retry it via ensureItem() and open once it lands, never at another image.
 */
export function openLightboxAtThumb(v, item, idx, cx) {
  if (!item) return false;
  const entry = mediaEntries(item).find((e) => e.idx === Number(idx) && e.type === "image");
  if (!entry) return false;
  const st = v.media?.lookup(v.config, entry);
  if (st?.state === "ready" && isSafeMediaPath(st.path)) return openLightboxForItem(v, item, entry.idx, cx, { queue: false });
  if (v.media && st?.state !== "unsupported") {
    v.media.pendingLightbox = { code: item.code, idx: entry.idx, exact: true };
    v.media.ensureItem(v, item, cx);
  }
  return false;
}

/** Lightbox items for the ready (cached) images of a card. */
export function lightboxItemsFor(v, item) {
  const entries = mediaEntries(item).filter((e) => e.type === "image");
  const out = [];
  for (const e of entries) {
    const ent = v.media?.lookup(v.config, e);
    if (ent?.state !== "ready" || !isSafeMediaPath(ent.path)) continue;
    out.push({
      idx: e.idx,
      path: ent.path,
      caption: `${String(item.code || "")} · image ${e.n + 1} of ${entries.length}`,
      url: mediaBrowserUrl(v.config, e),
    });
  }
  return out;
}

/**
 * Open the Lightbox for a card at attachment `idx`. If nothing is cached yet, queue the open and
 * kick the downloads (handler-only). Returns true when an overlay opened.
 */
export function openLightboxForItem(v, item, idx, cx, { queue = true } = {}) {
  if (!item) return false;
  const ready = lightboxItemsFor(v, item);
  if (!ready.length) {
    if (queue && hasImageMedia(item) && v.media) {
      v.media.pendingLightbox = { code: item.code, idx: Number(idx) || 0 };
      v.media.ensureItem(v, item, cx);
    }
    return false;
  }
  const at = Math.max(0, ready.findIndex((r) => r.idx === Number(idx)));
  const id = openLightbox({
    items: ready.map(({ path, caption, url }) => ({ path, caption, url })),
    idx: at,
    title: String(item.subject || item.code || "Attachments"),
  });
  return id !== null;
}

function imageElement(path, w, h) {
  const make = typeof kit.image === "function" ? kit.image : (typeof kit.img === "function" ? kit.img : null);
  if (!make) return null;
  let el = make(path).w(w).h(h).rounded(7);
  if (typeof el.object_fit === "function") el = el.object_fit("cover");
  return el;
}

function typeLabel(entry) {
  if (entry.type === "diagram") return "DIAGRAM";
  if (entry.type === "video") return "VIDEO";
  return entry.svg ? "SVG" : "IMAGE";
}

function renderAttachmentCard(v, t, item, entry, total, note = "") {
  const ts = typeScale();
  const url = mediaBrowserUrl(v.config, entry);
  const kindColor = entry.type === "video" ? (t.ansi5 || t.accent) : entry.type === "diagram" ? (t.ansi6 || t.accent) : t.muted;
  return v_flex()
    .id(`media-card-${item.code}-${entry.idx}`)
    .w(188)
    .flex_none()
    .p(8)
    .gap(6)
    .rounded(8)
    .bg(t.chrome || t.surface)
    .border_1()
    .border_color(t.border)
    .child(
      h_flex()
        .items_center()
        .justify_between()
        .gap(6)
        .child(pill(t, typeLabel(entry), { fg: kindColor, bg: tint(kindColor, "1c") }))
        .child(div().text_size(ts.pill).text_color(t.dim || t.muted).child(`${entry.n + 1} / ${total}`)),
    )
    .child(div().text_size(ts.cardTitle).font_semibold().text_color(t.foreground).truncate().child(`${String(item.code || "")} · attachment ${entry.n + 1}`))
    .when(Boolean(note), (el) => el.child(div().text_size(ts.pill).text_color(t.muted).child(note)))
    .child(
      actionButton(t, {
        id: `media-open-${item.code}-${entry.idx}`,
        label: "Open in browser ↗",
        icon: "external-link",
        disabled: !url,
        onClick: () => v.openMediaInBrowser(url),
      }),
    );
}

function renderThumb(v, t, item, entry, total, state) {
  const ts = typeScale();
  const ready = state?.state === "ready" && isSafeMediaPath(state.path);
  const img = ready ? imageElement(state.path, 132, 96) : null;
  const label = state?.state === "error" ? "Unavailable" : "Loading…";
  const body = img || v_flex()
    .size_full()
    .items_center()
    .justify_center()
    .gap(4)
    .child(iconEl("image", 16, t.muted))
    .child(div().text_size(ts.pill).text_color(t.muted).child(label));
  return div()
    .id(`media-thumb-${item.code}-${entry.idx}`)
    .relative()
    .w(132)
    .h(96)
    .flex_none()
    .rounded(8)
    .overflow_hidden()
    .bg(t.chrome || t.surface)
    .border_1()
    .border_color(t.border)
    .cursor_pointer()
    .hover((s) => s.border_color(t.accent))
    .on_click((_e, cx) => {
      if (cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
      v.openLightboxAt(item, entry.idx, cx);
    })
    .child(body)
    .child(
      div()
        .absolute()
        .top(5)
        .left(5)
        .px(5)
        .py(1)
        .rounded(5)
        .bg(tint(t.background, "cc"))
        .text_size(ts.pill)
        .font_semibold()
        .text_color(t.foreground)
        .child(`${entry.n + 1} / ${total}`),
    );
}

/** Detail gallery strip: image thumbs + attachment cards. Pure: reads MediaCache only. */
export function renderMediaGallery(v, t, item) {
  const ts = typeScale();
  const entries = mediaEntries(item);
  if (!entries.length) return null;
  const total = entries.length;
  const images = entries.filter((e) => e.type === "image");
  const tiles = entries.map((e) => {
    if (e.type !== "image") {
      return renderAttachmentCard(v, t, item, e, total, e.type === "video" ? "Video plays in your browser." : "Interactive diagram.");
    }
    const st = v.media?.lookup(v.config, e) || null;
    if (st?.state === "unsupported") return renderAttachmentCard(v, t, item, e, total, "Preview not available here.");
    return renderThumb(v, t, item, e, total, st);
  });
  return v_flex()
    .id(`media-gallery-${item.code}`)
    .w_full()
    .gap(6)
    .child(
      h_flex()
        .items_center()
        .justify_between()
        .child(div().text_size(ts.pill).font_semibold().text_color(t.muted).child(`Attachments · ${total}`))
        .when(images.length > 0, (el) => el.child(div().text_size(ts.pill).text_color(t.dim || t.muted).child("Space · Lightbox"))),
    )
    .child(h_flex().id(`media-strip-${item.code}`).w_full().gap(8).overflow_x_scrollbar().children(tiles));
}
