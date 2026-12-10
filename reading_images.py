"""Content-addressed raster figures for Clean Reader."""

from __future__ import annotations

import hashlib
import os
import re
import stat
from pathlib import Path

from mix_photos import (
    PhotoStoreError, _atomic_write_bytes, _detect_magic_format, _open_dir_nofollow,
    normalize_image_bytes,
)

IMAGE_ID = re.compile(r"[a-f0-9]{24}")
IMAGE_FILE = re.compile(r"([a-f0-9]{24})\.(jpg|png)")
IMAGE_TOKEN = re.compile(r"^((?:> ?)*[ \t]*)!\[[^\]\n]{0,200}\]\(rimg:([a-f0-9]{24}|[0-9]{1,8})\)$")
MAX_FIGURES = 6
MAX_BYTES = 5 * 1024 * 1024
MAX_STORE_BYTES = 150 * 1024 * 1024
_FORMATS = {"jpg": "JPEG", "png": "PNG", "gif": "GIF", "webp": "WEBP"}


def _open_store(state_dir: Path, *, create: bool = False) -> int:
    fd = _open_dir_nofollow(state_dir / "reading_images", create_leaf=create)
    if os.fstat(fd).st_mode & 0o077:
        os.close(fd)
        raise PhotoStoreError("reading image directory must be private")
    return fd


def save_image(state_dir: Path, raw: bytes) -> dict:
    fmt = _FORMATS.get(_detect_magic_format(raw))
    if not fmt or len(raw) > MAX_BYTES:
        raise PhotoStoreError("unsupported or oversized reading image")
    data, ext, w, h, alpha = normalize_image_bytes(raw, max_edge=1600, allow_formats=(fmt,), reading=True)
    if len(data) > MAX_BYTES:
        raise PhotoStoreError("encoded reading image exceeds size limit")
    image_id = hashlib.sha256(data).hexdigest()[:24]
    fd = _open_store(state_dir, create=True)
    try:
        _atomic_write_bytes(fd, f"{image_id}.{ext}", data)
    finally:
        os.close(fd)
    return {"id": image_id, "w": w, "h": h, "alpha": alpha}


def read_image(state_dir: Path, image_id: str) -> tuple[bytes, str] | None:
    if not IMAGE_ID.fullmatch(image_id):
        return None
    try:
        fd = _open_store(state_dir)
        try:
            for ext, ctype in (("jpg", "image/jpeg"), ("png", "image/png")):
                try:
                    file_fd = os.open(f"{image_id}.{ext}", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                except FileNotFoundError:
                    continue
                with os.fdopen(file_fd, "rb") as file:
                    info = os.fstat(file.fileno())
                    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                            or info.st_mode & 0o077 or not 0 < info.st_size <= MAX_BYTES):
                        return None
                    data = file.read(MAX_BYTES + 1)
                    if hashlib.sha256(data).hexdigest()[:24] == image_id:
                        return data, ctype
        finally:
            os.close(fd)
    except (OSError, PhotoStoreError):
        pass
    return None


def garbage_collect(state_dir: Path, items: list[dict]) -> None:
    try:
        fd = _open_store(state_dir)
    except (OSError, PhotoStoreError):
        return
    try:
        referenced = {image["id"] for item in items for image in item.get("images", [])}
        kept = []
        for name in os.listdir(fd):
            match = IMAGE_FILE.fullmatch(name)
            if not match:
                continue
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) and not stat.S_ISLNK(info.st_mode):
                continue
            if match[1] not in referenced or stat.S_ISLNK(info.st_mode):
                os.unlink(name, dir_fd=fd)
            else:
                kept.append((info.st_mtime_ns, info.st_size, name))
        total = sum(size for _, size, _ in kept)
        for _, size, name in sorted(kept):
            if total <= MAX_STORE_BYTES:
                break
            os.unlink(name, dir_fd=fd)
            total -= size
    finally:
        os.close(fd)
