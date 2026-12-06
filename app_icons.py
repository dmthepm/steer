#!/usr/bin/env python3
"""app_icons.py: High-craft geometric SVG app icons, pre-rendered PNG loader, and custom icon custody."""

from __future__ import annotations

import base64
import email.parser
import email.policy
import errno
import io
import json
import os
import re
import secrets
import sqlite3
import stat
import struct
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    from PIL import Image as _PILImage
except ImportError:  # pragma: no cover - stdlib fallback for minimal installs
    _PILImage = None

MIN_ICON_DIM = 16
MAX_ICON_DIM = 2048
MAX_PNG_DECOMPRESSED_BYTES = MAX_ICON_DIM * MAX_ICON_DIM * 4 + MAX_ICON_DIM * 2

STATIC_ICONS_SUBDIR = Path("icons")
DEFAULT_ICON_PRESET = "obsidian"
MAX_CUSTOM_ICON_BYTES = 2 * 1024 * 1024
MAX_PRESET_PNG_BYTES = 512 * 1024
PNG_SIG = b"\x89PNG\r\n\x1a\n"
JPEG_SIG = b"\xff\xd8\xff"
CUSTOM_ICON_EXTS: Tuple[Tuple[str, str], ...] = (
    (".png", "image/png"),
    (".jpg", "image/jpeg"),
    (".webp", "image/webp"),
)
CUSTOM_ICON_STEM = "custom-icon"
POLYGLOT_HEADER_RE = re.compile(rb"(?:<\s*svg\b|<\s*\?xml\b|<\s*!doctype\b|<\s*html\b|<\s*script\b)", re.IGNORECASE)

ICON_PRESET_META: Tuple[Dict[str, str], ...] = (
    {"id": "obsidian", "name": "Obsidian", "tagline": "Obsidian Minimal", "bg": "#111113", "accent": "#F59E0B"},
    {"id": "twilight", "name": "Twilight", "tagline": "Kyoto Compass Helm", "bg": "#151728", "accent": "#E7B868"},
    {"id": "forest", "name": "Forest", "tagline": "Forest Sanctuary Helm", "bg": "#12241D", "accent": "#52B788"},
    {"id": "ceramic", "name": "Ceramic", "tagline": "Sunlit Ceramic", "bg": "#C85A32", "accent": "#FAF6EE"},
    {"id": "paper", "name": "Paper", "tagline": "Studio Paper", "bg": "#FAF7F2", "accent": "#C85A32"},
)
VALID_PRESETS = frozenset(item["id"] for item in ICON_PRESET_META)
VALID_ICON_SELECTIONS = VALID_PRESETS | frozenset({"custom", "avatar"})

ICON_SVGS: Dict[str, str] = {
    "twilight": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 180 180">
  <defs>
    <linearGradient id="tw-bg" x1="0" y1="0" x2="180" y2="180" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#1A1D33"/>
      <stop offset="100%" stop-color="#0E101D"/>
    </linearGradient>
    <linearGradient id="tw-ring" x1="36" y1="36" x2="144" y2="144" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#F2CA7E"/>
      <stop offset="100%" stop-color="#C89646"/>
    </linearGradient>
  </defs>
  <rect width="180" height="180" rx="40" fill="url(#tw-bg)"/>
  <rect x="1.5" y="1.5" width="177" height="177" rx="38.5" fill="none" stroke="#E7B868" stroke-opacity="0.16" stroke-width="1.5"/>
  <circle cx="90" cy="90" r="56" fill="none" stroke="url(#tw-ring)" stroke-width="3"/>
  <circle cx="90" cy="90" r="46" fill="none" stroke="#E7B868" stroke-opacity="0.24" stroke-width="1"/>
  <line x1="90" y1="24" x2="90" y2="38" stroke="#E7B868" stroke-width="3.2" stroke-linecap="round"/>
  <line x1="90" y1="142" x2="90" y2="156" stroke="#E7B868" stroke-opacity="0.65" stroke-width="2.6" stroke-linecap="round"/>
  <line x1="24" y1="90" x2="38" y2="90" stroke="#E7B868" stroke-opacity="0.65" stroke-width="2.6" stroke-linecap="round"/>
  <line x1="142" y1="90" x2="156" y2="90" stroke="#E7B868" stroke-width="3.2" stroke-linecap="round"/>
  <polygon points="128,52 77,77 90,90" fill="#FAF7F2"/>
  <polygon points="128,52 103,103 90,90" fill="#E7B868"/>
  <polygon points="52,128 77,77 90,90" fill="#5D6487" fill-opacity="0.72"/>
  <polygon points="52,128 103,103 90,90" fill="#363B59"/>
  <circle cx="90" cy="90" r="7.5" fill="#E7B868"/>
  <circle cx="90" cy="90" r="3.2" fill="#121424"/>
</svg>
""",
    "forest": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 180 180">
  <defs>
    <linearGradient id="fo-bg" x1="0" y1="0" x2="180" y2="180" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#142921"/>
      <stop offset="100%" stop-color="#0A1611"/>
    </linearGradient>
    <linearGradient id="fo-ring" x1="36" y1="36" x2="144" y2="144" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#6DD1A1"/>
      <stop offset="100%" stop-color="#3E966C"/>
    </linearGradient>
  </defs>
  <rect width="180" height="180" rx="40" fill="url(#fo-bg)"/>
  <rect x="1.5" y="1.5" width="177" height="177" rx="38.5" fill="none" stroke="#52B788" stroke-opacity="0.18" stroke-width="1.5"/>
  <circle cx="90" cy="90" r="56" fill="none" stroke="url(#fo-ring)" stroke-width="3"/>
  <circle cx="90" cy="90" r="46" fill="none" stroke="#D4AF6A" stroke-opacity="0.28" stroke-width="1"/>
  <line x1="90" y1="24" x2="90" y2="38" stroke="#D4AF6A" stroke-width="3.2" stroke-linecap="round"/>
  <line x1="90" y1="142" x2="90" y2="156" stroke="#52B788" stroke-opacity="0.7" stroke-width="2.6" stroke-linecap="round"/>
  <line x1="24" y1="90" x2="38" y2="90" stroke="#52B788" stroke-opacity="0.7" stroke-width="2.6" stroke-linecap="round"/>
  <line x1="142" y1="90" x2="156" y2="90" stroke="#D4AF6A" stroke-width="3.2" stroke-linecap="round"/>
  <polygon points="128,52 77,77 90,90" fill="#F4EFE4"/>
  <polygon points="128,52 103,103 90,90" fill="#52B788"/>
  <polygon points="52,128 77,77 90,90" fill="#2A5140"/>
  <polygon points="52,128 103,103 90,90" fill="#1C392D"/>
  <circle cx="90" cy="90" r="7.5" fill="#D4AF6A"/>
  <circle cx="90" cy="90" r="3.2" fill="#0F1F18"/>
</svg>
""",
    "obsidian": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 180 180">
  <defs>
    <linearGradient id="ob-bg" x1="0" y1="0" x2="180" y2="180" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#17171A"/>
      <stop offset="100%" stop-color="#08080A"/>
    </linearGradient>
  </defs>
  <rect width="180" height="180" rx="40" fill="url(#ob-bg)"/>
  <rect x="1.5" y="1.5" width="177" height="177" rx="38.5" fill="none" stroke="#FAF7F2" stroke-opacity="0.12" stroke-width="1.5"/>
  <circle cx="90" cy="90" r="56" fill="none" stroke="#FAF7F2" stroke-opacity="0.16" stroke-width="2"/>
  <path d="M52 102 L124 54 L94 128 L84 96 Z" fill="#FAF7F2"/>
  <path d="M84 96 L124 54 L94 128 Z" fill="#D8D4CC"/>
  <circle cx="131" cy="49" r="7.5" fill="#F59E0B"/>
</svg>
""",
    "ceramic": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 180 180">
  <defs>
    <linearGradient id="ce-bg" x1="0" y1="0" x2="180" y2="180" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#CE5F36"/>
      <stop offset="100%" stop-color="#A33E1C"/>
    </linearGradient>
  </defs>
  <rect width="180" height="180" rx="40" fill="url(#ce-bg)"/>
  <rect x="1.5" y="1.5" width="177" height="177" rx="38.5" fill="none" stroke="#FAF6EE" stroke-opacity="0.22" stroke-width="1.5"/>
  <circle cx="90" cy="90" r="56" fill="none" stroke="#FAF6EE" stroke-opacity="0.9" stroke-width="3"/>
  <circle cx="90" cy="90" r="46" fill="none" stroke="#FAF6EE" stroke-opacity="0.28" stroke-width="1"/>
  <line x1="90" y1="24" x2="90" y2="38" stroke="#FAF6EE" stroke-width="3.2" stroke-linecap="round"/>
  <line x1="90" y1="142" x2="90" y2="156" stroke="#FAF6EE" stroke-opacity="0.72" stroke-width="2.6" stroke-linecap="round"/>
  <line x1="24" y1="90" x2="38" y2="90" stroke="#FAF6EE" stroke-opacity="0.72" stroke-width="2.6" stroke-linecap="round"/>
  <line x1="142" y1="90" x2="156" y2="90" stroke="#FAF6EE" stroke-width="3.2" stroke-linecap="round"/>
  <polygon points="128,52 77,77 90,90" fill="#FAF6EE"/>
  <polygon points="128,52 103,103 90,90" fill="#F4D3A1"/>
  <polygon points="52,128 77,77 90,90" fill="#7D2D13" fill-opacity="0.65"/>
  <polygon points="52,128 103,103 90,90" fill="#63220D" fill-opacity="0.82"/>
  <circle cx="90" cy="90" r="7.5" fill="#FAF6EE"/>
  <circle cx="90" cy="90" r="3.2" fill="#A94320"/>
</svg>
""",
    "paper": """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 180 180">
  <defs>
    <linearGradient id="pa-bg" x1="0" y1="0" x2="180" y2="180" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#FCF9F3"/>
      <stop offset="100%" stop-color="#ECE5D7"/>
    </linearGradient>
  </defs>
  <rect width="180" height="180" rx="40" fill="url(#pa-bg)"/>
  <rect x="2" y="2" width="176" height="176" rx="38" fill="none" stroke="#1A1918" stroke-opacity="0.14" stroke-width="2"/>
  <circle cx="90" cy="90" r="56" fill="none" stroke="#1A1918" stroke-width="3"/>
  <circle cx="90" cy="90" r="46" fill="none" stroke="#1A1918" stroke-opacity="0.22" stroke-width="1"/>
  <line x1="90" y1="24" x2="90" y2="38" stroke="#C85A32" stroke-width="3.4" stroke-linecap="round"/>
  <line x1="90" y1="142" x2="90" y2="156" stroke="#1A1918" stroke-opacity="0.65" stroke-width="2.6" stroke-linecap="round"/>
  <line x1="24" y1="90" x2="38" y2="90" stroke="#1A1918" stroke-opacity="0.65" stroke-width="2.6" stroke-linecap="round"/>
  <line x1="142" y1="90" x2="156" y2="90" stroke="#C85A32" stroke-width="3.4" stroke-linecap="round"/>
  <polygon points="128,52 77,77 90,90" fill="#C85A32"/>
  <polygon points="128,52 103,103 90,90" fill="#A94320"/>
  <polygon points="52,128 77,77 90,90" fill="#46423D"/>
  <polygon points="52,128 103,103 90,90" fill="#1A1918"/>
  <circle cx="90" cy="90" r="7.5" fill="#1A1918"/>
  <circle cx="90" cy="90" r="3.2" fill="#FAF7F2"/>
</svg>
""",
}


def get_preset_svg(preset: str) -> bytes:
    key = preset if preset in ICON_SVGS else DEFAULT_ICON_PRESET
    return ICON_SVGS[key].encode("utf-8")


def _read_dir_file_safe(directory: Path, filename: str, max_bytes: int) -> Optional[bytes]:
    """Read a regular non-symlink file directly inside directory via dir_fd + O_NOFOLLOW|O_NONBLOCK."""
    if not filename or "/" in filename or "\\" in filename or filename in (".", ".."):
        return None
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    leaf_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
    try:
        dfd = os.open(str(directory), dir_flags)
    except OSError:
        return None
    try:
        try:
            fd = os.open(filename, leaf_flags, dir_fd=dfd)
        except OSError:
            return None
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size <= 0 or st.st_size > max_bytes:
                return None
            chunks: List[bytes] = []
            total = 0
            while True:
                chunk = os.read(fd, min(65536, max_bytes - total + 1))
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    return None
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            os.close(fd)
    finally:
        os.close(dfd)


def load_preset_icon_png(preset: str, size: int = 180, *, static_dir: Optional[Path] = None) -> Optional[bytes]:
    """Load pre-rendered 180x180 or 512x512 PNG for an allowlisted preset strictly via dir_fd."""
    key = preset if preset in VALID_PRESETS else DEFAULT_ICON_PRESET
    sz = 512 if int(size) == 512 else 180
    base = Path(static_dir) if static_dir is not None else (Path(__file__).resolve().parent / "static")
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    leaf_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
    try:
        sfd = os.open(str(base), dir_flags)
    except OSError:
        return None
    try:
        try:
            ifd = os.open("icons", dir_flags, dir_fd=sfd)
        except OSError:
            return None
        try:
            fname = f"{key}-{sz}.png"
            try:
                fd = os.open(fname, leaf_flags, dir_fd=ifd)
            except OSError:
                return None
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode) or st.st_size <= 0 or st.st_size > MAX_PRESET_PNG_BYTES:
                    return None
                chunks: List[bytes] = []
                total = 0
                while True:
                    chunk = os.read(fd, min(65536, MAX_PRESET_PNG_BYTES - total + 1))
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_PRESET_PNG_BYTES:
                        return None
                    chunks.append(chunk)
                return b"".join(chunks)
            finally:
                os.close(fd)
        finally:
            os.close(ifd)
    finally:
        os.close(sfd)


def _check_icon_dims(w: int, h: int, fmt: str) -> None:
    if not (MIN_ICON_DIM <= w <= MAX_ICON_DIM and MIN_ICON_DIM <= h <= MAX_ICON_DIM):
        raise ValueError(f"{fmt} dimensions out of bounds ({w}x{h}; require {MIN_ICON_DIM}..{MAX_ICON_DIM})")


def _validate_png_stdlib(data: bytes) -> Tuple[int, int]:
    if len(data) < 33 or data[:8] != PNG_SIG:
        raise ValueError("invalid or truncated PNG signature")
    pos = 8
    w = h = 0
    saw_ihdr = False
    saw_iend = False
    idat_parts: List[bytes] = []
    chunk_count = 0
    while pos < len(data):
        if pos + 12 > len(data):
            raise ValueError("truncated PNG chunk header")
        chunk_count += 1
        if chunk_count > 4096:
            raise ValueError("excessive PNG chunk count")
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        ctype = data[pos + 4 : pos + 8]
        data_start = pos + 8
        data_end = data_start + length
        crc_end = data_end + 4
        if crc_end > len(data):
            raise ValueError(f"truncated PNG chunk {ctype!r}")
        cdata = data[data_start:data_end]
        want_crc = struct.unpack(">I", data[data_end:crc_end])[0]
        got_crc = zlib.crc32(ctype + cdata) & 0xFFFFFFFF
        if got_crc != want_crc:
            raise ValueError(f"corrupt PNG CRC in chunk {ctype!r}")
        if not saw_ihdr:
            if ctype != b"IHDR" or length != 13:
                raise ValueError("PNG must start with valid 13-byte IHDR chunk")
            w, h, bit_depth, color_type, comp, filt, interlace = struct.unpack(">IIBBBBB", cdata)
            _check_icon_dims(w, h, "PNG")
            if bit_depth not in (1, 2, 4, 8, 16) or color_type not in (0, 2, 3, 4, 6):
                raise ValueError("unsupported PNG IHDR color format")
            if comp != 0 or filt != 0 or interlace not in (0, 1):
                raise ValueError("unsupported PNG IHDR compression/filter/interlace")
            saw_ihdr = True
        elif ctype == b"IDAT":
            if length > 0:
                idat_parts.append(cdata)
        elif ctype in (b"tEXt", b"zTXt", b"iTXt"):
            if POLYGLOT_HEADER_RE.search(cdata[:4096]):
                raise ValueError("SVG/HTML/XML/script content inside PNG metadata is refused")
        elif ctype == b"IEND":
            if length != 0:
                raise ValueError("non-empty PNG IEND chunk")
            saw_iend = True
            pos = crc_end
            break
        pos = crc_end
    if not saw_ihdr or not saw_iend or pos != len(data):
        raise ValueError("incomplete PNG or trailing garbage bytes after IEND")
    if not idat_parts:
        raise ValueError("PNG contains no IDAT image data")
    try:
        decomp = zlib.decompressobj()
        out = decomp.decompress(b"".join(idat_parts), MAX_PNG_DECOMPRESSED_BYTES + 1)
        if len(out) > MAX_PNG_DECOMPRESSED_BYTES or not decomp.eof:
            raise ValueError("PNG IDAT stream incomplete or exceeds pixel budget")
        if decomp.unused_data:
            raise ValueError("trailing bytes inside PNG IDAT stream")
    except zlib.error as exc:
        raise ValueError(f"corrupt PNG IDAT stream: {exc}") from None
    return w, h


def _validate_jpeg_stdlib(data: bytes) -> Tuple[int, int]:
    if len(data) < 32 or data[:2] != b"\xff\xd8":
        raise ValueError("invalid or truncated JPEG header")
    if not data.endswith(b"\xff\xd9"):
        raise ValueError("JPEG missing trailing EOI marker or has trailing bytes")
    pos = 2
    dims: Optional[Tuple[int, int]] = None
    saw_sos = False
    sof_markers = frozenset({0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF})
    while pos < len(data):
        if data[pos] != 0xFF:
            raise ValueError("corrupt JPEG marker framing")
        while pos < len(data) and data[pos] == 0xFF:
            pos += 1
        if pos >= len(data):
            raise ValueError("truncated JPEG marker")
        marker = data[pos]
        pos += 1
        if marker == 0xD9:  # EOI
            if pos != len(data):
                raise ValueError("trailing garbage bytes after JPEG EOI")
            break
        if marker == 0x01 or (0xD0 <= marker <= 0xD7):  # standalone RST/TEM
            continue
        if pos + 2 > len(data):
            raise ValueError("truncated JPEG segment length")
        seg_len = struct.unpack(">H", data[pos : pos + 2])[0]
        if seg_len < 2 or pos + seg_len > len(data):
            raise ValueError("truncated or invalid JPEG segment")
        seg_body = data[pos + 2 : pos + seg_len]
        if marker in sof_markers:
            if len(seg_body) < 6:
                raise ValueError("truncated JPEG SOF frame")
            h, w = struct.unpack(">HH", seg_body[1:5])
            _check_icon_dims(w, h, "JPEG")
            dims = (w, h)
        elif marker == 0xDA:  # SOS: entropy-coded scan runs until terminating EOI
            if dims is None:
                raise ValueError("JPEG SOS encountered before SOF frame")
            saw_sos = True
            scan_start = pos + seg_len
            if scan_start >= len(data) - 2:
                raise ValueError("truncated JPEG entropy scan payload")
            # Walk entropy-coded scan until EOI (\xff\xd9) ensuring zero trailing garbage
            i = scan_start
            found_eoi = False
            while i < len(data) - 1:
                if data[i] == 0xFF:
                    nxt = data[i + 1]
                    if nxt == 0x00 or (0xD0 <= nxt <= 0xD7):
                        i += 2
                        continue
                    if nxt == 0xFF:
                        i += 1
                        continue
                    if nxt == 0xD9:
                        if i + 2 != len(data):
                            raise ValueError("trailing bytes after JPEG EOI")
                        found_eoi = True
                        break
                    raise ValueError(f"unexpected JPEG marker 0x{nxt:02x} inside scan")
                i += 1
            if not found_eoi:
                raise ValueError("JPEG scan did not terminate at EOI")
            pos = len(data)
            break
        pos += seg_len
    if dims is None or not saw_sos:
        raise ValueError("incomplete JPEG (missing SOF frame or SOS image scan)")
    return dims


def _validate_webp_stdlib(data: bytes) -> Tuple[int, int]:
    if len(data) < 20 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise ValueError("invalid or truncated WebP container header")
    riff_size = struct.unpack("<I", data[4:8])[0]
    if riff_size + 8 != len(data):
        raise ValueError("WebP RIFF container size mismatch (truncated or trailing bytes)")
    pos = 12
    dims: Optional[Tuple[int, int]] = None
    has_image_chunk = False
    while pos < len(data):
        if pos + 8 > len(data):
            raise ValueError("truncated WebP chunk header")
        fourcc = data[pos : pos + 4]
        clen = struct.unpack("<I", data[pos + 4 : pos + 8])[0]
        cstart = pos + 8
        cend = cstart + clen
        padded_end = cend + (clen & 1)
        if padded_end > len(data):
            raise ValueError(f"truncated WebP chunk {fourcc!r}")
        cdata = data[cstart:cend]
        if fourcc == b"VP8 ":
            if len(cdata) < 10 or cdata[3:6] != b"\x9d\x01\x2a":
                raise ValueError("invalid WebP VP8 keyframe header")
            w = struct.unpack("<H", cdata[6:8])[0] & 0x3FFF
            h = struct.unpack("<H", cdata[8:10])[0] & 0x3FFF
            _check_icon_dims(w, h, "WebP")
            dims = (w, h)
            has_image_chunk = True
        elif fourcc == b"VP8L":
            if len(cdata) < 5 or cdata[0] != 0x2F:
                raise ValueError("invalid WebP VP8L lossless header")
            bits = struct.unpack("<I", cdata[1:5])[0]
            w = (bits & 0x3FFF) + 1
            h = ((bits >> 14) & 0x3FFF) + 1
            _check_icon_dims(w, h, "WebP")
            dims = (w, h)
            has_image_chunk = True
        elif fourcc == b"VP8X":
            if len(cdata) != 10:
                raise ValueError("invalid WebP VP8X header length")
            w = 1 + (cdata[4] | (cdata[5] << 8) | (cdata[6] << 16))
            h = 1 + (cdata[7] | (cdata[8] << 8) | (cdata[9] << 16))
            _check_icon_dims(w, h, "WebP")
            dims = (w, h)
        pos = padded_end
    if dims is None or not has_image_chunk:
        raise ValueError("incomplete WebP container (missing VP8/VP8L image bitstream)")
    return dims


def validate_and_sanitize_custom_icon(raw: bytes) -> Tuple[bytes, str, str]:
    """Validate complete raster PNG/JPEG/WebP <= 2 MiB (16..2048px) and canonically re-encode via Pillow when available."""
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        raise ValueError("icon payload is empty")
    data = bytes(raw)
    if len(data) > MAX_CUSTOM_ICON_BYTES:
        raise ValueError(f"icon exceeds max size ({MAX_CUSTOM_ICON_BYTES // (1024 * 1024)} MB)")
    if POLYGLOT_HEADER_RE.search(data[:4096]):
        raise ValueError("SVG/HTML/XML/script content is refused; upload a plain PNG, JPEG, or WebP image")

    # 1. Strict stdlib structural & trailing-byte validation (works even without Pillow)
    if data[:8] == PNG_SIG:
        _validate_png_stdlib(data)
        detected_fmt = "PNG"
        ctype, ext = ("image/png", ".png")
    elif data.startswith(JPEG_SIG):
        _validate_jpeg_stdlib(data)
        detected_fmt = "JPEG"
        ctype, ext = ("image/jpeg", ".jpg")
    elif len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        _validate_webp_stdlib(data)
        detected_fmt = "WEBP"
        ctype, ext = ("image/webp", ".webp")
    else:
        raise ValueError("unsupported icon format: upload a valid PNG, JPEG, or WebP raster image")

    # 2. Fail closed if Pillow is unavailable — NEVER store raw un-decoded caller bytes!
    if _PILImage is None:
        raise ValueError(
            "custom icon upload requires Pillow for safe pixel decoding and re-encoding; use a built-in preset instead"
        )

    # 3. Full pixel decode + brand-new pixel-only RGBA PNG re-encode (strips ICC/EXIF/tEXt/iTXt/zTXt/trailing bytes)
    orig_max_pixels = _PILImage.MAX_IMAGE_PIXELS
    _PILImage.MAX_IMAGE_PIXELS = MAX_ICON_DIM * MAX_ICON_DIM
    try:
        with _PILImage.open(io.BytesIO(data)) as im_check:
            if (im_check.format or "").upper() != detected_fmt:
                raise ValueError(f"decoded image format mismatch ({im_check.format!r} vs {detected_fmt!r})")
            _check_icon_dims(im_check.width, im_check.height, detected_fmt)
            im_check.verify()
        with _PILImage.open(io.BytesIO(data)) as im_dec:
            _check_icon_dims(im_dec.width, im_dec.height, detected_fmt)
            im_dec.load()
            rgba = im_dec.convert("RGBA")
            clean = _PILImage.frombytes("RGBA", rgba.size, rgba.tobytes())
            out_buf = io.BytesIO()
            clean.save(out_buf, format="PNG", pnginfo=None, optimize=True)
            clean_png = out_buf.getvalue()
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"failed to decode raster image: {exc}") from None
    finally:
        _PILImage.MAX_IMAGE_PIXELS = orig_max_pixels
    if not clean_png or len(clean_png) > MAX_CUSTOM_ICON_BYTES:
        raise ValueError("re-encoded icon exceeds size bounds")
    return (clean_png, "image/png", ".png")


def validate_custom_icon_bytes(raw: bytes) -> Tuple[str, str]:
    """Validate uploaded custom icon strictly as a complete raster PNG/JPEG/WebP <= 2 MiB (16..2048px)."""
    _, ctype, ext = validate_and_sanitize_custom_icon(raw)
    return (ctype, ext)


def save_custom_icon(runtime_assets_dir: Path, raw: bytes) -> Tuple[str, str]:
    """Validate, canonically sanitize, and atomically save custom raster icon (0600) inside runtime_assets_dir via dir_fd."""
    clean_bytes, ctype, ext = validate_and_sanitize_custom_icon(raw)
    d = Path(runtime_assets_dir)
    d.mkdir(parents=True, exist_ok=True)
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    w_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    dfd = os.open(str(d), dir_flags)
    try:
        target_name = f"{CUSTOM_ICON_STEM}{ext}"
        tmp_name = f".{CUSTOM_ICON_STEM}.{os.getpid()}.{secrets.token_hex(6)}.tmp"
        tfd = os.open(tmp_name, w_flags, 0o600, dir_fd=dfd)
        try:
            view = memoryview(clean_bytes)
            written = 0
            while written < len(clean_bytes):
                written += os.write(tfd, view[written:])
            os.fchmod(tfd, 0o600)
            os.fsync(tfd)
        except Exception:
            os.close(tfd)
            try:
                os.unlink(tmp_name, dir_fd=dfd)
            except OSError:
                pass
            raise
        os.close(tfd)
        try:
            os.replace(tmp_name, target_name, src_dir_fd=dfd, dst_dir_fd=dfd)
        except Exception:
            try:
                os.unlink(tmp_name, dir_fd=dfd)
            except OSError:
                pass
            raise
        # Remove any stale custom-icon with a different extension
        for other_ext, _ in CUSTOM_ICON_EXTS:
            if other_ext != ext:
                try:
                    os.unlink(f"{CUSTOM_ICON_STEM}{other_ext}", dir_fd=dfd)
                except OSError:
                    pass
        try:
            os.fsync(dfd)
        except OSError:
            pass
    finally:
        os.close(dfd)
    return ctype, target_name


def clear_custom_icon(runtime_assets_dir: Path) -> bool:
    """Remove any uploaded custom raster icon from runtime_assets_dir safely via dir_fd."""
    d = Path(runtime_assets_dir)
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    try:
        dfd = os.open(str(d), dir_flags)
    except OSError:
        return False
    removed = False
    try:
        for ext, _ in CUSTOM_ICON_EXTS:
            try:
                os.unlink(f"{CUSTOM_ICON_STEM}{ext}", dir_fd=dfd)
                removed = True
            except OSError as exc:
                if exc.errno != errno.ENOENT:
                    pass
    finally:
        os.close(dfd)
    return removed


def load_custom_icon(runtime_assets_dir: Path) -> Optional[Tuple[bytes, str]]:
    """Return (bytes, content_type) of the uploaded custom icon if present and valid."""
    for ext, ctype in CUSTOM_ICON_EXTS:
        data = _read_dir_file_safe(Path(runtime_assets_dir), f"{CUSTOM_ICON_STEM}{ext}", MAX_CUSTOM_ICON_BYTES)
        if data is not None:
            return (data, ctype)
    return None


def load_legacy_avatar(runtime_assets_dir: Path) -> Optional[Tuple[bytes, str]]:
    data = _read_dir_file_safe(Path(runtime_assets_dir), "avatar.jpg", MAX_CUSTOM_ICON_BYTES)
    if data is not None:
        return (data, "image/jpeg")
    return None


def has_custom_icon(runtime_assets_dir: Path) -> bool:
    return load_custom_icon(runtime_assets_dir) is not None


def resolve_active_icon(
    preset: str,
    runtime_assets_dir: Path,
    *,
    size: int = 180,
    prefer_svg: bool = False,
    static_dir: Optional[Path] = None,
) -> Tuple[bytes, str]:
    """Resolve active icon bytes + Content-Type for presets, custom uploads, or legacy avatar."""
    sel = str(preset or DEFAULT_ICON_PRESET).strip().lower()
    if sel == "custom":
        custom = load_custom_icon(runtime_assets_dir)
        if custom is not None:
            return custom
        sel = DEFAULT_ICON_PRESET
    elif sel == "avatar":
        av = load_legacy_avatar(runtime_assets_dir)
        if av is not None:
            return av
        sel = DEFAULT_ICON_PRESET

    if sel not in VALID_PRESETS:
        sel = DEFAULT_ICON_PRESET
    if prefer_svg:
        return (get_preset_svg(sel), "image/svg+xml")
    png = load_preset_icon_png(sel, size=size, static_dir=static_dir)
    if png is not None:
        return (png, "image/png")
    return (get_preset_svg(sel), "image/svg+xml")


def build_manifest_json(*, app_name: str = "Steer", icon_rev: int = 1) -> str:
    rev_q = f"?v={int(icon_rev)}"
    name = str(app_name or "Steer")
    return json.dumps(
        {
            "name": name,
            "short_name": name,
            "start_url": "/",
            "display": "standalone",
            "background_color": "#111110",
            "theme_color": "#111110",
            "icons": [
                {"src": f"/icon-180.png{rev_q}", "sizes": "180x180", "type": "image/png", "purpose": "any"},
                {"src": f"/icon-512.png{rev_q}", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
                {"src": f"/icon.svg{rev_q}", "sizes": "any", "type": "image/svg+xml", "purpose": "any"},
            ],
        },
        indent=2,
    )


def read_appearance_state(
    conn: sqlite3.Connection,
    runtime_assets_dir: Path,
    *,
    default_preset: str = DEFAULT_ICON_PRESET,
) -> Dict[str, Any]:
    row_p = conn.execute("SELECT value FROM meta WHERE key = 'appearance:icon_preset'").fetchone()
    row_r = conn.execute("SELECT value FROM meta WHERE key = 'appearance:icon_rev'").fetchone()
    default_p = str(default_preset or DEFAULT_ICON_PRESET).strip().lower()
    if default_p not in VALID_PRESETS:
        default_p = DEFAULT_ICON_PRESET
    preset = str(row_p["value"]).strip().lower() if row_p and row_p["value"] else default_p
    has_custom = has_custom_icon(runtime_assets_dir)
    has_avatar = load_legacy_avatar(runtime_assets_dir) is not None
    if preset == "custom" and not has_custom:
        preset = default_p
    elif preset == "avatar" and not has_avatar:
        preset = default_p
    elif preset not in VALID_ICON_SELECTIONS:
        preset = default_p
    try:
        rev = max(1, int(row_r["value"])) if row_r and row_r["value"] else 1
    except (TypeError, ValueError):
        rev = 1
    return {
        "icon_preset": preset,
        "has_custom_icon": has_custom,
        "has_avatar": has_avatar,
        "icon_rev": rev,
        "icon_url": f"/icon-active?v={rev}",
        "presets": [{**p, "preview_url": f"/static/icons/{p['id']}-180.png"} for p in ICON_PRESET_META],
    }


def write_appearance_preset(
    conn: sqlite3.Connection,
    runtime_assets_dir: Path,
    preset: str,
    *,
    default_preset: str = DEFAULT_ICON_PRESET,
) -> Dict[str, Any]:
    key = str(preset or "").strip().lower()
    if key not in VALID_ICON_SELECTIONS:
        raise ValueError(f"unsupported icon preset: {preset!r}")
    if key == "custom" and not has_custom_icon(runtime_assets_dir):
        raise ValueError("no custom icon uploaded yet")
    if key == "avatar" and load_legacy_avatar(runtime_assets_dir) is None:
        raise ValueError("no legacy avatar.jpg present")
    cur = read_appearance_state(conn, runtime_assets_dir, default_preset=default_preset)
    new_rev = cur["icon_rev"] + 1
    with conn:
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('appearance:icon_preset', ?)", (key,))
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('appearance:icon_rev', ?)", (str(new_rev),))
    return read_appearance_state(conn, runtime_assets_dir, default_preset=default_preset)


def extract_icon_upload_bytes(ctype: str, raw_content_type: str, raw_req: bytes) -> Optional[bytes]:
    """Decode raw raster bytes from JSON base64, multipart/form-data, or direct image/* upload."""
    if ctype == "application/json":
        obj = json.loads(raw_req.decode("utf-8"))
        b64 = str((obj or {}).get("data_base64") or "").strip()
        if "," in b64 and b64.lower().startswith("data:"):
            b64 = b64.split(",", 1)[1].strip()
        return base64.b64decode(b64, validate=True)
    if ctype == "multipart/form-data":
        msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(
            f"Content-Type: {raw_content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1") + raw_req
        )
        for part in msg.iter_parts():
            if part.get_content_disposition() == "form-data":
                payload_part = part.get_payload(decode=True)
                if payload_part:
                    return bytes(payload_part)
        return b""
    if ctype in ("image/png", "image/jpeg", "image/webp"):
        return raw_req
    return None
