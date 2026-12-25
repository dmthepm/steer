"""Smaller WebP previews of large rasters: attachments (/media/<id>[/<idx>]?v=preview) and the operator's
Empty-deck photos (/api/photos/<id>?v=preview).

The original on disk is never changed, and every other request gets it untouched. A preview exists only
with Pillow and its WebP codec installed (Steer has no required third-party dependency). Any problem (no
Pillow, a corrupt or oversized image, an unsafe cache directory or file, a preview not clearly smaller)
answers None and the caller serves the original.
"""
from __future__ import annotations

import hashlib
import io
import os
import secrets
import stat
import threading
import warnings
from collections import OrderedDict
from typing import Any, Optional
from urllib.parse import parse_qs

try:
    from PIL import Image, ImageOps, features  # type: ignore[import-untyped]
    HAS_WEBP = bool(features.check("webp"))
except Exception:
    Image = ImageOps = features = None  # type: ignore[assignment]
    HAS_WEBP = False

RASTER_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
PIL_FORMATS = frozenset({"PNG", "JPEG", "MPO", "WEBP"})
MIN_SOURCE_BYTES = 120 * 1024
MAX_PIXELS = 50_000_000
PREVIEW_WIDTH = 780
KEEP_RATIO = 0.85
CACHE_DIRNAME = "media_previews"
CACHE_MAX_FILES = 200
CACHE_MAX_BYTES = 64 * 1024 * 1024
_O = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
_ENCODE_SEM = threading.BoundedSemaphore(2)
# Originals whose preview failed or was not smaller: served as they are, never encoded again this run.
_SKIP: "OrderedDict[str, None]" = OrderedDict()
_SKIP_MAX = 512
_SKIP_LOCK = threading.Lock()


def wants_preview(query: str) -> bool:
    """Only an exact, single v=preview asks for a preview; anything else gets the original."""
    try:
        return parse_qs(query or "", keep_blank_values=True).get("v") == ["preview"]
    except ValueError:
        return False


def cache_name(st: os.stat_result) -> str:
    """One name per original's identity and version: a changed or replaced file gets a new preview."""
    key = f"{st.st_dev}:{st.st_ino}:{st.st_size}:{st.st_mtime_ns}:v1"
    return hashlib.sha256(key.encode("ascii")).hexdigest() + ".webp"


def _skip(name: str) -> None:
    with _SKIP_LOCK:
        _SKIP[name] = None
        while len(_SKIP) > _SKIP_MAX:
            _SKIP.popitem(last=False)


def _open_cache_dir(root: Any) -> Optional[int]:
    """The private cache directory, opened without following a symlink; None if it is not ours alone."""
    path = os.path.join(os.fspath(root), CACHE_DIRNAME)
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    dfd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | _O)
    st = os.fstat(dfd)
    if st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) & 0o077:
        os.close(dfd)
        return None
    return dfd


def _open_regular(name: str, dfd: int) -> int:
    """Open a cached preview; a symlink fails (ELOOP) and anything but a non-empty regular file is refused."""
    fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | _O, dir_fd=dfd)
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_size <= 0:
        os.close(fd)
        raise OSError("not a regular preview file")
    return fd


def _encode(fd: int, size: int) -> Optional[bytes]:
    """The WebP preview of the original open at fd, or None when it would not be clearly smaller."""
    if not _ENCODE_SEM.acquire(timeout=10):
        raise TimeoutError("preview encoders busy")
    try:
        with os.fdopen(os.dup(fd), "rb") as fh, warnings.catch_warnings():
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            fh.seek(0)
            with Image.open(fh) as src:
                w, h = src.size
                # Header dimensions only: nothing is decoded before this check.
                if src.format not in PIL_FORMATS or w <= 0 or h <= 0 or w * h > MAX_PIXELS:
                    return None
                im = ImageOps.exif_transpose(src)
                alpha = im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info)
                if im.mode != ("RGBA" if alpha else "RGB"):
                    im = im.convert("RGBA" if alpha else "RGB")
                w, h = im.size
                quality = 85
                if w > PREVIEW_WIDTH:
                    im = im.resize((PREVIEW_WIDTH, max(1, round(h * PREVIEW_WIDTH / w))), Image.LANCZOS)
                    quality = 82
                out = io.BytesIO()
                im.save(out, "WEBP", quality=quality, method=4)
        data = out.getvalue()
        return data if len(data) < size * KEEP_RATIO else None
    finally:
        _ENCODE_SEM.release()


def _store(dfd: int, name: str, data: bytes) -> int:
    """Write atomically (0600 temp file in the same directory, then replace) and open what was written."""
    tmp = f".tmp-{secrets.token_hex(8)}"
    wfd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O, 0o600, dir_fd=dfd)
    try:
        with os.fdopen(wfd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
    except BaseException:
        try:
            os.unlink(tmp, dir_fd=dfd)
        except OSError:
            pass
        raise
    return _open_regular(name, dfd)


def forget(st: os.stat_result, root: Any) -> None:
    """Drop the cached preview of a deleted original (`st` is that file's own stat)."""
    try:
        dfd = _open_cache_dir(root)
        if dfd is None:
            return
        try:
            os.unlink(cache_name(st), dir_fd=dfd)
        finally:
            os.close(dfd)
    except OSError:
        pass


def prune(dfd: int, keep: str = "") -> None:
    """Oldest previews (by mtime) go until at most CACHE_MAX_FILES files and CACHE_MAX_BYTES remain."""
    files = []
    with os.scandir(dfd) as entries:
        for entry in entries:
            if not entry.name.endswith(".webp"):
                continue
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                files.append((st.st_mtime_ns, entry.name, st.st_size))
    files.sort()
    count, total = len(files), sum(f[2] for f in files)
    for _, name, size in files:
        if count <= CACHE_MAX_FILES and total <= CACHE_MAX_BYTES:
            return
        if name == keep:
            continue
        try:
            os.unlink(name, dir_fd=dfd)
        except OSError:
            continue
        count -= 1
        total -= size


def open_preview(fd: int, st: os.stat_result, ext: str, root: Any) -> Optional[int]:
    """An open fd of the WebP preview of the original open at fd, or None to serve the original.

    `st` is the original's fstat and `root` the directory holding the preview cache. The original's file
    position is back at 0 on return either way."""
    if not HAS_WEBP or root is None or ext.lower() not in RASTER_EXTS or st.st_size <= MIN_SOURCE_BYTES:
        return None
    name = cache_name(st)
    with _SKIP_LOCK:
        if name in _SKIP:
            return None
    dfd = None
    try:
        dfd = _open_cache_dir(root)
        if dfd is None:
            return None
        try:
            out = _open_regular(name, dfd)
            os.utime(out)  # recently used: pruned last
            return out
        except FileNotFoundError:
            pass
        try:
            data = _encode(fd, st.st_size)
        except TimeoutError:
            return None  # busy now: try again on a later request
        except Exception:
            data = None  # corrupt or unsupported: served as it is from now on
        if data is None:
            _skip(name)
            return None
        out = _store(dfd, name, data)
        try:
            prune(dfd, keep=name)
        except OSError:
            pass
        return out
    except Exception:
        return None
    finally:
        if dfd is not None:
            os.close(dfd)
        try:
            os.lseek(fd, 0, os.SEEK_SET)
        except OSError:
            pass
