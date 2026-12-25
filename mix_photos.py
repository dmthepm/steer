"""Private local-only photo store for Steer's Empty-Deck Mix.

Stores operator-uploaded photos strictly inside <state_dir>/photos/ (0700 dir,
0600 files) using component-wise O_NOFOLLOW | O_DIRECTORY containment, random
hex IDs (never trusting client filenames), magic-byte + Pillow re-encoding
(stripping all EXIF/GPS metadata and capping max edge at 1600px), and atomic
0600 O_EXCL + fsync + os.replace writes. Uploads fail closed when Pillow is
missing: raw bytes are never stored without decode and metadata stripping.
"""

from __future__ import annotations

import base64
import datetime as dt
import io
import json
import os
import re
import secrets
import subprocess
import stat
import sys
import tempfile
import threading
import warnings
from email.parser import BytesParser
from email.policy import default as email_policy
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

import media_preview

MAX_IMAGE_PIXELS = 40_000_000

try:
    from PIL import Image, ImageOps  # type: ignore[import-untyped]
    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    _HAS_PIL = True
except Exception:
    Image = None  # type: ignore[assignment]
    ImageOps = None  # type: ignore[assignment]
    _HAS_PIL = False

PHOTOS_DIRNAME = "photos"
INDEX_FILENAME = "index.json"
MAX_PHOTOS = 60
MAX_REQUEST_BYTES = 8 * 1024 * 1024
MAX_RAW_IMAGE_BYTES = 8 * 1024 * 1024
MAX_INDEX_BYTES = 512 * 1024
MAX_IMAGE_EDGE = 1600
MAX_CONVERTED_BYTES = 32 * 1024 * 1024
_CONVERT_SEM = threading.BoundedSemaphore(2)
HEIF_BRANDS = {
    b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"hevm", b"hevs",
    b"heif", b"mif1", b"msf1", b"miaf", b"avif", b"avis", b"avci", b"avcs",
    b"MiHE", b"MiPr",
}
ALLOWED_PIL_FORMATS = ("JPEG", "MPO", "PNG", "WEBP", "GIF", "BMP", "TIFF")
UNSUPPORTED_FORMAT_MSG = "unsupported image format; upload JPEG, PNG, WebP, HEIC, GIF, or TIFF"

PHOTO_ID_RE = re.compile(r"^[a-f0-9]{16,32}$")
PHOTO_FILE_RE = re.compile(r"^([a-f0-9]{16,32})\.(jpg|png|webp)$")
EXT_TO_CTYPE: Dict[str, str] = {
    "jpg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
}


class PhotoStoreError(ValueError):
    """Raised on invalid photo uploads, quota exceeded, or unsafe storage state."""


class PhotoQuotaError(PhotoStoreError):
    """Raised when the local photo library is already at MAX_PHOTOS."""


class PhotoUnavailableError(PhotoStoreError):
    """Raised when upload preparation is unavailable or busy."""


class PreparedPhoto(NamedTuple):
    encoded: bytes
    ext: str
    width: Optional[int]
    height: Optional[int]


PILLOW_REQUIRED_MSG = "Photo uploads require Pillow (pip install Pillow) for image validation and EXIF stripping"


def valid_photo_id(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    s = raw.strip().lower()
    return s if PHOTO_ID_RE.fullmatch(s) else ""


def _open_dir_nofollow(path: Path, *, create_leaf: bool = False) -> int:
    """Open an absolute directory by stepping from / with O_NOFOLLOW | O_DIRECTORY."""
    target = Path(os.path.abspath(os.path.expanduser(str(path))))
    if not target.is_absolute() or ".." in target.parts:
        raise PhotoStoreError("invalid photo storage directory")
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parts = target.parts[1:]
    try:
        for idx, part in enumerate(parts):
            is_leaf = idx == len(parts) - 1
            try:
                next_fd = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if create_leaf and is_leaf:
                    try:
                        os.mkdir(part, 0o700, dir_fd=fd)
                    except FileExistsError:
                        pass
                    next_fd = os.open(part, flags, dir_fd=fd)
                else:
                    raise
            os.close(fd)
            fd = next_fd
        st = os.fstat(fd)
        if not stat.S_ISDIR(st.st_mode):
            raise PhotoStoreError("photo directory is not a directory")
        if st.st_uid != os.getuid() or (st.st_mode & 0o022):
            raise PhotoStoreError("photo directory must be operator-owned and not group/world-writable")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _open_photos_dir(state_dir: Path, *, create: bool = False) -> Optional[int]:
    parent_fd = _open_dir_nofollow(state_dir, create_leaf=False)
    try:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        try:
            pfd = os.open(PHOTOS_DIRNAME, flags, dir_fd=parent_fd)
        except FileNotFoundError:
            if not create:
                return None
            try:
                os.mkdir(PHOTOS_DIRNAME, 0o700, dir_fd=parent_fd)
            except FileExistsError:
                pass
            pfd = os.open(PHOTOS_DIRNAME, flags, dir_fd=parent_fd)
        try:
            st = os.fstat(pfd)
            if not stat.S_ISDIR(st.st_mode):
                raise PhotoStoreError("photos path is not a directory")
            if st.st_uid != os.getuid() or (st.st_mode & 0o022):
                raise PhotoStoreError("photos directory must be operator-owned and not group/world-writable")
            if create and (st.st_mode & 0o077):
                try:
                    os.fchmod(pfd, 0o700)
                except OSError:
                    pass
            return pfd
        except BaseException:
            os.close(pfd)
            raise
    finally:
        os.close(parent_fd)


def _detect_magic_format(raw: bytes) -> Optional[str]:
    """Allow known raster signatures only; container brands still require decoder validation."""
    if len(raw) < 12:
        return None
    head_l = raw[:256].lstrip().lower()
    if head_l.startswith((b"<svg", b"<?xml", b"<!doctype", b"<html", b"<script")):
        return None
    if raw[:3] == b"\xff\xd8\xff":
        return "jpg"
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "webp"
    if raw[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if raw[:2] == b"BM":
        return "bmp"
    if raw[:4] in (b"II*\x00", b"MM\x00*"):
        return "tiff"
    if raw[4:8] == b"ftyp":
        box_size = int.from_bytes(raw[:4], "big")
        major_off, compat_off = 8, 16
        if box_size == 1 and len(raw) >= 24:
            box_size = int.from_bytes(raw[8:16], "big")
            major_off, compat_off = 16, 24
        if (major_off + 4 <= box_size <= min(len(raw), 4096) and box_size % 4 == 0):
            brands = [raw[major_off:major_off + 4]] + [raw[i:i + 4] for i in range(compat_off, box_size, 4)]
            if any(brand in HEIF_BRANDS for brand in brands):
                return "heif"
    return None


def _check_pixel_budget(size: Tuple[int, int]) -> None:
    """Reject from header dimensions alone, before any pixel buffer is allocated."""
    w, h = int(size[0]), int(size[1])
    if w <= 0 or h <= 0 or w * h > MAX_IMAGE_PIXELS:
        raise PhotoStoreError(f"image exceeds {MAX_IMAGE_PIXELS:,} pixel limit")


def _open_image(blob: bytes) -> Any:
    """Open lazily (header only). Pillow merely warns between 1x and 2x its limit; we enforce our own."""
    assert Image is not None
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", Image.DecompressionBombWarning)
        try:
            img = Image.open(io.BytesIO(blob))
        except Image.DecompressionBombError:
            raise PhotoStoreError(f"image exceeds {MAX_IMAGE_PIXELS:,} pixel limit") from None
    try:
        _check_pixel_budget(img.size)
    except BaseException:
        img.close()
        raise
    return img


def _trusted_magick() -> Optional[str]:
    """Require root custody of the resolved system executable and every ancestor."""
    fd = None
    try:
        binary = Path(os.path.realpath("/usr/bin/magick", strict=True))
        directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        fd = os.open("/", directory_flags)
        for index, component in enumerate(binary.parts[1:], start=1):
            info = os.fstat(fd)
            if info.st_uid != 0 or info.st_mode & 0o022:
                return None
            flags = (os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                     if index == len(binary.parts) - 1 else directory_flags)
            child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        if (stat.S_ISREG(info.st_mode) and info.st_uid == 0
                and not info.st_mode & 0o022 and info.st_mode & 0o111):
            return str(binary)
        return None
    except OSError:
        return None
    finally:
        if fd is not None:
            os.close(fd)


def _convert_heif(blob: bytes) -> bytes:
    """Decode only in a bounded worker, then let Pillow validate and normalize the PNG."""
    binary = _trusted_magick()
    if binary is None:
        raise PhotoStoreError("HEIC/HEIF/AVIF requires trusted ImageMagick magick; upload JPEG, PNG, or WebP")
    with tempfile.TemporaryDirectory(prefix="steer-heif-") as tmpdir:
        os.chmod(tmpdir, 0o700)
        source = os.path.join(tmpdir, "input")
        target = os.path.join(tmpdir, "output.png")
        fd = os.open(source, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(blob)
        command = [binary, "-limit", "memory", "128MiB", "-limit", "map", "256MiB",
                   "-limit", "disk", "0", "-limit", "area", "40MP",
                   "-limit", "width", "10000", "-limit", "height", "10000",
                   "-limit", "time", "10", "-limit", "thread", "1"]
        options = {"shell": False, "env": {"PATH": "/usr/bin:/bin", "MAGICK_TEMPORARY_PATH": tmpdir},
                   "timeout": 12, "check": True, "stderr": subprocess.DEVNULL}
        # Ping reads dimensions before allocating the decoder's full pixel buffer.
        dimensions = subprocess.run(command + ["-ping", f"heic:{source}[0]", "-format", "%w %h", "info:"],
                                    stdout=subprocess.PIPE, **options).stdout
        width, height = dimensions.split()
        _check_pixel_budget((int(width), int(height)))
        subprocess.run(command + [f"heic:{source}[0]", "-auto-orient", "-strip", f"png:{target}"],
                       stdout=subprocess.DEVNULL, **options)
        fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_CONVERTED_BYTES:
                raise PhotoStoreError("invalid converted photo size or file")
            result = stream.read(MAX_CONVERTED_BYTES + 1)
            if len(result) > MAX_CONVERTED_BYTES:
                raise PhotoStoreError("converted photo exceeds size limit")
            return result


def validate_and_normalize_photo(raw: bytes) -> Tuple[bytes, str, Optional[int], Optional[int]]:
    """Validate image bytes and strip all EXIF/GPS metadata by re-encoding with Pillow (required)."""
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        raise PhotoStoreError("empty image upload")
    blob = bytes(raw)
    if len(blob) > MAX_RAW_IMAGE_BYTES:
        raise PhotoStoreError(f"photo exceeds {MAX_RAW_IMAGE_BYTES // (1024 * 1024)} MiB limit")

    magic_ext = _detect_magic_format(blob)
    if magic_ext is None:
        sys.stderr.write(f"mix_photos: rejected category=unsupported_magic bytes={len(blob)}\n")
        raise PhotoStoreError(UNSUPPORTED_FORMAT_MSG)

    if not _HAS_PIL or Image is None or ImageOps is None:
        raise PhotoUnavailableError(PILLOW_REQUIRED_MSG)

    if magic_ext == "heif":
        try:
            blob = _convert_heif(blob)
        except PhotoStoreError:
            raise
        except Exception as exc:
            raise PhotoStoreError(f"invalid or corrupt image ({type(exc).__name__})") from None
    encoded, ext, w, h, _ = normalize_image_bytes(
        blob, max_edge=MAX_IMAGE_EDGE, allow_formats=ALLOWED_PIL_FORMATS,
    )
    return encoded, ext, w, h


def normalize_image_bytes(
    blob: bytes, *, max_edge: int, allow_formats: Tuple[str, ...], reading: bool = False,
) -> Tuple[bytes, str, int, int, bool]:
    """Decode the first frame and encode fresh raster pixels without source metadata."""
    if not _HAS_PIL or Image is None or ImageOps is None:
        raise PhotoUnavailableError(PILLOW_REQUIRED_MSG)
    try:
        with _open_image(blob) as check_img:
            if check_img.format not in allow_formats:
                if not reading:
                    sys.stderr.write(f"mix_photos: rejected category=unsupported_decoded bytes={len(blob)}\n")
                raise PhotoStoreError(UNSUPPORTED_FORMAT_MSG)
            w, h = check_img.size
            if reading and (min(w, h) < 48 or w * h < 10_000 or max(w, h) > 5 * min(w, h)):
                raise PhotoStoreError("unsuitable article image dimensions")
            check_img.verify()
        with _open_image(blob) as src_img:
            src_img.seek(0)
            src_img.load()
            oriented = ImageOps.exif_transpose(src_img)
            if max(oriented.size) > max_edge:
                oriented.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
            w, h = oriented.size
            has_alpha = oriented.mode in ("RGBA", "LA") or (
                "transparency" in oriented.info and (reading or oriented.mode == "P")
            )
            clean = Image.new("RGBA" if has_alpha else "RGB", oriented.size)
            clean.paste(oriented.convert(clean.mode))
            out_buf = io.BytesIO()
            if has_alpha:
                clean.save(out_buf, format="PNG", optimize=True)
                out_ext = "png"
            else:
                clean.save(out_buf, format="JPEG", quality=85 if reading else 88, optimize=True)
                out_ext = "jpg"
                if reading and clean.getcolors(257) is not None:
                    png = io.BytesIO()
                    clean.save(png, format="PNG", optimize=True)
                    if png.tell() < out_buf.tell():
                        out_buf, out_ext = png, "png"
            encoded = out_buf.getvalue()
            if not encoded or len(encoded) > MAX_RAW_IMAGE_BYTES:
                raise PhotoStoreError("encoded photo exceeds size limit")
            return encoded, out_ext, w, h, has_alpha
    except PhotoStoreError:
        raise
    except Exception as exc:
        raise PhotoStoreError(f"invalid or corrupt image ({type(exc).__name__})") from None


def extract_upload_bytes(content_type: str, body: bytes) -> bytes:
    """Extract raw photo bytes from JSON {data_b64} or multipart/form-data upload body."""
    if not body or len(body) > MAX_REQUEST_BYTES:
        raise PhotoStoreError(f"upload exceeds {MAX_REQUEST_BYTES // (1024 * 1024)} MiB limit")
    base_ct = (content_type or "").split(";", 1)[0].strip().lower()
    if base_ct == "application/octet-stream":
        return body
    if base_ct == "application/json":
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise PhotoStoreError("invalid JSON upload body") from None
        if not isinstance(payload, dict):
            raise PhotoStoreError("expected a JSON object")
        raw_b64 = payload.get("data_b64")
        if not isinstance(raw_b64, str) or not raw_b64.strip():
            raise PhotoStoreError("data_b64 is required")
        cleaned_b64 = raw_b64.strip()
        if cleaned_b64.startswith("data:") and "," in cleaned_b64:
            cleaned_b64 = cleaned_b64.split(",", 1)[1].strip()
        try:
            return base64.b64decode(cleaned_b64, validate=True)
        except Exception:
            raise PhotoStoreError("invalid base64 image data") from None

    if base_ct == "multipart/form-data":
        header = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1", errors="ignore")
        msg = BytesParser(policy=email_policy).parsebytes(header + body)
        if not msg.is_multipart():
            raise PhotoStoreError("invalid multipart form payload")
        for part in msg.iter_parts():
            disp = part.get_content_disposition()
            name = part.get_param("name", header="content-disposition")
            if disp == "form-data" and (name in ("photo", "file") or part.get_filename()):
                data = part.get_payload(decode=True)
                if data:
                    return bytes(data)
        raise PhotoStoreError("no photo file found in multipart upload")

    raise PhotoStoreError("expected application/json, multipart/form-data, or application/octet-stream")


def _read_index(dir_fd: int) -> Dict[str, Dict[str, Any]]:
    try:
        fd = os.open(INDEX_FILENAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    except FileNotFoundError:
        return {}
    except OSError:
        return {}
    try:
        with os.fdopen(fd, "rb") as fh:
            st = os.fstat(fh.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or (st.st_mode & 0o022):
                return {}
            data = fh.read(MAX_INDEX_BYTES + 1)
            if len(data) > MAX_INDEX_BYTES:
                return {}
        raw = json.loads(data.decode("utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _atomic_write_bytes(dir_fd: int, filename: str, data: bytes) -> None:
    tmp_name = f".photo-{secrets.token_hex(8)}.tmp"
    out_fd = os.open(tmp_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
    try:
        with os.fdopen(out_fd, "wb") as fh:
            os.fchmod(fh.fileno(), 0o600)
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, filename, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        tmp_name = ""
        os.fsync(dir_fd)
    finally:
        if tmp_name:
            try:
                os.unlink(tmp_name, dir_fd=dir_fd)
            except OSError:
                pass


def _scan_photos(dir_fd: int) -> List[Dict[str, Any]]:
    index = _read_index(dir_fd)
    items: List[Tuple[str, Dict[str, Any]]] = []
    for entry in sorted(os.listdir(dir_fd)):
        m = PHOTO_FILE_RE.fullmatch(entry)
        if not m:
            continue
        pid, ext = m.group(1), m.group(2)
        try:
            st = os.lstat(entry, dir_fd=dir_fd)
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or (st.st_mode & 0o022):
            continue
        meta = index.get(pid) if isinstance(index.get(pid), dict) else {}
        created_at = str(meta.get("created_at") or "").strip()
        if not created_at:
            created_at = dt.datetime.fromtimestamp(st.st_mtime, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        w = meta.get("width") if type(meta.get("width")) is int and meta.get("width", 0) > 0 else None
        h = meta.get("height") if type(meta.get("height")) is int and meta.get("height", 0) > 0 else None
        items.append((
            created_at,
            {
                "id": pid,
                "url": f"/api/photos/{pid}",
                "width": w,
                "height": h,
                "created_at": created_at,
                "_ext": ext,
            },
        ))
    items.sort(key=lambda pair: (pair[0], pair[1]["id"]), reverse=True)
    return [row for _, row in items[:MAX_PHOTOS]]


def list_photos(state_dir: Path) -> List[Dict[str, Any]]:
    """List valid stored local photos newest-first (fail-closed to [] if absent or invalid)."""
    try:
        pfd = _open_photos_dir(state_dir, create=False)
    except (OSError, PhotoStoreError):
        return []
    if pfd is None:
        return []
    try:
        rows = _scan_photos(pfd)
        return [{k: v for k, v in r.items() if not k.startswith("_")} for r in rows]
    finally:
        os.close(pfd)


def prepare_photo_upload(raw_bytes: bytes, filename: str = "") -> PreparedPhoto:
    """Decode and strip metadata outside the app lock; filenames are never trusted."""
    if not _CONVERT_SEM.acquire(blocking=False):
        raise PhotoUnavailableError("photo upload busy; retry in a moment")
    try:
        return PreparedPhoto(*validate_and_normalize_photo(raw_bytes))
    finally:
        _CONVERT_SEM.release()


def commit_prepared_photo(
    state_dir: Path,
    prepared: PreparedPhoto,
    *,
    now_dt: Optional[dt.datetime] = None,
) -> Tuple[Dict[str, Any], int]:
    """Check quota and atomically store prepared bytes while the caller holds its lock."""
    encoded, ext, width, height = prepared
    pfd = _open_photos_dir(state_dir, create=True)
    assert pfd is not None
    try:
        existing = _scan_photos(pfd)
        if len(existing) >= MAX_PHOTOS:
            raise PhotoQuotaError(f"photo limit reached ({MAX_PHOTOS} photos max)")
        pid = secrets.token_hex(12)
        filename = f"{pid}.{ext}"
        _atomic_write_bytes(pfd, filename, encoded)
        now = now_dt if now_dt is not None else dt.datetime.now(dt.timezone.utc)
        created_at = now.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        index = _read_index(pfd)
        index[pid] = {
            "ext": ext,
            "width": width,
            "height": height,
            "created_at": created_at,
        }
        # Prune index entries that no longer exist on disk
        live_ids = {r["id"] for r in existing} | {pid}
        clean_index = {k: v for k, v in index.items() if k in live_ids and isinstance(v, dict)}
        _atomic_write_bytes(pfd, INDEX_FILENAME, (json.dumps(clean_index, sort_keys=True) + "\n").encode("utf-8"))
        photo = {
            "id": pid,
            "url": f"/api/photos/{pid}",
            "width": width,
            "height": height,
            "created_at": created_at,
        }
        return photo, len(existing) + 1
    finally:
        os.close(pfd)


def store_photo(
    state_dir: Path,
    raw_bytes: bytes,
    filename: str = "",
    *,
    now_dt: Optional[dt.datetime] = None,
) -> Tuple[Dict[str, Any], int]:
    """Prepare and store one photo. Concurrent callers must serialize the commit."""
    prepared = prepare_photo_upload(raw_bytes, filename)
    return commit_prepared_photo(state_dir, prepared, now_dt=now_dt)


def _open_photo(state_dir: Path, photo_id: str) -> Optional[Tuple[int, os.stat_result, str]]:
    """Open one stored photo via O_NOFOLLOW as (fd, stat, ext); None if absent or not a safe file of ours."""
    pid = valid_photo_id(photo_id)
    if not pid:
        return None
    try:
        pfd = _open_photos_dir(state_dir, create=False)
    except (OSError, PhotoStoreError):
        return None
    if pfd is None:
        return None
    try:
        for ext in EXT_TO_CTYPE:
            try:
                fd = os.open(f"{pid}.{ext}", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=pfd)
            except FileNotFoundError:
                continue
            except OSError:
                return None
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or (st.st_mode & 0o022):
                os.close(fd)
                return None
            return fd, st, ext
        return None
    finally:
        os.close(pfd)


def read_photo_bytes(state_dir: Path, photo_id: str) -> Optional[Tuple[bytes, str]]:
    """Read photo bytes and strict Content-Type; returns None if not found."""
    opened = _open_photo(state_dir, photo_id)
    if opened is None:
        return None
    fd, _, ext = opened
    with os.fdopen(fd, "rb") as fh:
        data = fh.read(MAX_RAW_IMAGE_BYTES + 1)
    if not data or len(data) > MAX_RAW_IMAGE_BYTES:
        return None
    return data, EXT_TO_CTYPE[ext]


def read_photo_preview(state_dir: Path, photo_id: str) -> Optional[Tuple[bytes, str]]:
    """The photo's small WebP preview, or None when the stored photo itself should be served."""
    opened = _open_photo(state_dir, photo_id)
    if opened is None:
        return None
    fd, st, ext = opened
    try:
        preview_fd = media_preview.open_preview(fd, st, f".{ext}", state_dir)
        if preview_fd is None:
            return None
        with os.fdopen(preview_fd, "rb") as fh:
            data = fh.read()
        if os.fstat(fd).st_nlink == 0:  # deleted while it was being encoded: leave no copy behind
            media_preview.forget(st, state_dir)
            return None
        return data, "image/webp"
    finally:
        os.close(fd)


def delete_photo(state_dir: Path, photo_id: str) -> Tuple[bool, int]:
    """Safely delete a stored photo (regular file only, O_NOFOLLOW). Returns (deleted, remaining_count)."""
    pid = valid_photo_id(photo_id)
    if not pid:
        raise PhotoStoreError("invalid photo id")
    pfd = _open_photos_dir(state_dir, create=False)
    if pfd is None:
        return False, 0
    try:
        deleted = False
        for ext in EXT_TO_CTYPE:
            filename = f"{pid}.{ext}"
            try:
                st = os.lstat(filename, dir_fd=pfd)
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(st.st_mode):
                raise PhotoStoreError("refusing to delete non-regular photo entry")
            os.unlink(filename, dir_fd=pfd)
            media_preview.forget(st, state_dir)
            deleted = True
            break
        remaining = _scan_photos(pfd)
        if deleted:
            index = _read_index(pfd)
            index.pop(pid, None)
            live_ids = {r["id"] for r in remaining}
            clean_index = {k: v for k, v in index.items() if k in live_ids and isinstance(v, dict)}
            _atomic_write_bytes(pfd, INDEX_FILENAME, (json.dumps(clean_index, sort_keys=True) + "\n").encode("utf-8"))
        return deleted, len(remaining)
    finally:
        os.close(pfd)


def make_demo_photo_bytes() -> bytes:
    """Create a calm, tiny, valid procedural JPEG/PNG sample photo for --demo mode."""
    if _HAS_PIL and Image is not None:
        w, h = 480, 320
        img = Image.new("RGB", (w, h), (26, 26, 30))
        px = img.load()
        for y in range(h):
            t = y / max(1, h - 1)
            # Soft warm dusk horizon gradient (calm, zero text, zero external assets)
            r = int(28 + 125 * (t ** 1.35))
            g = int(26 + 86 * (t ** 1.5))
            b = int(42 + 64 * (1.0 - abs(t - 0.45)))
            for x in range(w):
                if y > int(h * 0.66 + 14 * ((x / w) - 0.5) ** 2 * 4):
                    px[x, y] = (18, 19, 22)
                else:
                    px[x, y] = (min(255, r), min(255, g), min(255, b))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=86, optimize=True)
        return buf.getvalue()
    # Minimal valid 1x1 warm charcoal PNG fallback when PIL is absent
    return base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGBgAAAABAABJzQnCgAAAABJRU5ErkJggg=="
    )
