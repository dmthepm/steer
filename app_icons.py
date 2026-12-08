#!/usr/bin/env python3
"""app_icons.py: Steer permanent Heading Sweep SVG & pre-rendered PNG app icon loader."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

STATIC_ICONS_SUBDIR = Path("icons")
DEFAULT_ICON_PRESET = "heading-sweep"
ICON_ASSET_REV = 2
MAX_LEGACY_AVATAR_BYTES = 2 * 1024 * 1024
MAX_PRESET_PNG_BYTES = 512 * 1024

ICON_PRESET_META: Tuple[Dict[str, str], ...] = (
    {"id": DEFAULT_ICON_PRESET, "name": "Heading Sweep", "tagline": "Heading Sweep", "bg": "#0B0B0C", "accent": "#9C81F7"},
)
VALID_PRESETS = frozenset(item["id"] for item in ICON_PRESET_META)
VALID_ICON_SELECTIONS = VALID_PRESETS

HEADING_SWEEP_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" width="512" height="512">'
    '<rect width="512" height="512" fill="#0B0B0C"/>'
    '<g fill="#EDEDEA">'
    '<circle cx="224" cy="64" r="11.1"/><circle cx="256" cy="64" r="11.5"/><circle cx="288" cy="64" r="12.0"/>'
    '<circle cx="160" cy="96" r="10.0"/><circle cx="192" cy="96" r="10.5"/><circle cx="224" cy="96" r="11.0"/>'
    '<circle cx="256" cy="96" r="11.5"/><circle cx="288" cy="96" r="12.1"/><circle cx="320" cy="96" r="12.7"/>'
    '<circle cx="352" cy="96" r="13.2"/><circle cx="128" cy="128" r="9.4"/><circle cx="160" cy="128" r="9.8"/>'
    '<circle cx="192" cy="128" r="10.2"/><circle cx="224" cy="128" r="10.8"/><circle cx="256" cy="128" r="11.5"/>'
    '<circle cx="288" cy="128" r="12.3"/><circle cx="320" cy="128" r="13.0"/><circle cx="352" cy="128" r="13.5"/>'
    '<circle cx="384" cy="128" r="14.0"/><circle cx="96" cy="160" r="8.8"/><circle cx="128" cy="160" r="9.1"/>'
    '<circle cx="160" cy="160" r="9.4"/><circle cx="192" cy="160" r="9.9"/><circle cx="224" cy="160" r="10.6"/>'
    '<circle cx="256" cy="160" r="11.5"/><circle cx="288" cy="160" r="12.5"/><circle cx="320" cy="160" r="13.4"/>'
    '<circle cx="352" cy="160" r="14.0"/><circle cx="384" cy="160" r="3.5"/><circle cx="416" cy="160" r="3.5"/>'
    '<circle cx="96" cy="192" r="8.4"/><circle cx="128" cy="192" r="8.6"/><circle cx="160" cy="192" r="8.9"/>'
    '<circle cx="192" cy="192" r="9.4"/><circle cx="224" cy="192" r="10.2"/><circle cx="256" cy="192" r="11.5"/>'
    '<circle cx="288" cy="192" r="13.0"/><circle cx="320" cy="192" r="14.0"/><circle cx="352" cy="192" r="3.5"/>'
    '<circle cx="384" cy="192" r="3.5"/><circle cx="416" cy="192" r="3.5"/><circle cx="64" cy="224" r="8.0"/>'
    '<circle cx="96" cy="224" r="8.0"/><circle cx="128" cy="224" r="8.1"/><circle cx="160" cy="224" r="8.3"/>'
    '<circle cx="192" cy="224" r="8.6"/><circle cx="320" cy="224" r="3.5"/><circle cx="352" cy="224" r="3.6"/>'
    '<circle cx="384" cy="224" r="3.6"/><circle cx="416" cy="224" r="3.6"/><circle cx="448" cy="224" r="3.6"/>'
    '<circle cx="64" cy="256" r="7.6"/><circle cx="96" cy="256" r="7.6"/><circle cx="128" cy="256" r="7.6"/>'
    '<circle cx="160" cy="256" r="7.6"/><circle cx="192" cy="256" r="7.6"/><circle cx="320" cy="256" r="3.7"/>'
    '<circle cx="352" cy="256" r="3.7"/><circle cx="384" cy="256" r="3.7"/><circle cx="416" cy="256" r="3.7"/>'
    '<circle cx="448" cy="256" r="3.7"/><circle cx="64" cy="288" r="7.3"/><circle cx="96" cy="288" r="7.2"/>'
    '<circle cx="128" cy="288" r="7.1"/><circle cx="160" cy="288" r="7.0"/><circle cx="192" cy="288" r="6.7"/>'
    '<circle cx="320" cy="288" r="3.9"/><circle cx="352" cy="288" r="3.8"/><circle cx="384" cy="288" r="3.8"/>'
    '<circle cx="416" cy="288" r="3.8"/><circle cx="448" cy="288" r="3.7"/><circle cx="96" cy="320" r="6.8"/>'
    '<circle cx="128" cy="320" r="6.7"/><circle cx="160" cy="320" r="6.5"/><circle cx="192" cy="320" r="6.1"/>'
    '<circle cx="224" cy="320" r="5.6"/><circle cx="256" cy="320" r="5.0"/><circle cx="288" cy="320" r="4.5"/>'
    '<circle cx="320" cy="320" r="4.2"/><circle cx="352" cy="320" r="4.0"/><circle cx="384" cy="320" r="3.9"/>'
    '<circle cx="416" cy="320" r="3.9"/><circle cx="96" cy="352" r="6.6"/><circle cx="128" cy="352" r="6.4"/>'
    '<circle cx="160" cy="352" r="6.1"/><circle cx="192" cy="352" r="5.8"/><circle cx="224" cy="352" r="5.4"/>'
    '<circle cx="256" cy="352" r="5.0"/><circle cx="288" cy="352" r="4.6"/><circle cx="320" cy="352" r="4.3"/>'
    '<circle cx="352" cy="352" r="4.2"/><circle cx="384" cy="352" r="4.0"/><circle cx="416" cy="352" r="4.0"/>'
    '<circle cx="128" cy="384" r="6.1"/><circle cx="160" cy="384" r="5.9"/><circle cx="192" cy="384" r="5.6"/>'
    '<circle cx="224" cy="384" r="5.3"/><circle cx="256" cy="384" r="5.0"/><circle cx="288" cy="384" r="4.7"/>'
    '<circle cx="320" cy="384" r="4.5"/><circle cx="352" cy="384" r="4.3"/><circle cx="384" cy="384" r="4.2"/>'
    '<circle cx="160" cy="416" r="5.7"/><circle cx="192" cy="416" r="5.5"/><circle cx="224" cy="416" r="5.2"/>'
    '<circle cx="256" cy="416" r="5.0"/><circle cx="288" cy="416" r="4.7"/><circle cx="320" cy="416" r="4.5"/>'
    '<circle cx="352" cy="416" r="4.4"/><circle cx="224" cy="448" r="5.2"/><circle cx="256" cy="448" r="5.0"/>'
    '<circle cx="288" cy="448" r="4.8"/>'
    '</g>'
    '<path fill="#9C81F7" d="M267.3 267.3L408.7 125.9L386.1 103.3L244.7 244.7Z"/>'
    '<circle cx="256" cy="256" r="38" fill="#9C81F7"/>'
    '<circle cx="256" cy="256" r="13" fill="#0B0B0C"/>'
    '</svg>\n'
)

ICON_SVGS: Dict[str, str] = {
    DEFAULT_ICON_PRESET: HEADING_SWEEP_SVG,
}


def get_preset_svg(preset: str = DEFAULT_ICON_PRESET) -> bytes:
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


def load_preset_icon_png(preset: str = DEFAULT_ICON_PRESET, size: int = 180, *, static_dir: Optional[Path] = None) -> Optional[bytes]:
    """Load pre-rendered 180x180 or 512x512 PNG for Steer's permanent icon strictly via dir_fd."""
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


def load_legacy_avatar(runtime_assets_dir: Path) -> Optional[Tuple[bytes, str]]:
    data = _read_dir_file_safe(Path(runtime_assets_dir), "avatar.jpg", MAX_LEGACY_AVATAR_BYTES)
    if data is not None:
        return (data, "image/jpeg")
    return None


def resolve_active_icon(
    preset: str = DEFAULT_ICON_PRESET,
    runtime_assets_dir: Optional[Path] = None,
    *,
    size: int = 180,
    prefer_svg: bool = False,
    static_dir: Optional[Path] = None,
) -> Tuple[bytes, str]:
    """Resolve Steer's permanent Heading Sweep icon bytes + Content-Type."""
    _ = (preset, runtime_assets_dir)
    if prefer_svg:
        return (get_preset_svg(DEFAULT_ICON_PRESET), "image/svg+xml")
    png = load_preset_icon_png(DEFAULT_ICON_PRESET, size=size, static_dir=static_dir)
    if png is not None:
        return (png, "image/png")
    return (get_preset_svg(DEFAULT_ICON_PRESET), "image/svg+xml")


def build_manifest_json(*, app_name: str = "Steer", icon_rev: int = ICON_ASSET_REV) -> str:
    rev_q = f"?v={max(ICON_ASSET_REV, int(icon_rev))}"
    name = str(app_name or "Steer")
    return json.dumps(
        {
            "name": name,
            "short_name": name,
            "start_url": "/",
            "display": "standalone",
            "background_color": "#0B0B0C",
            "theme_color": "#0B0B0C",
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
    _ = (runtime_assets_dir, default_preset)
    row_r = conn.execute("SELECT value FROM meta WHERE key = 'appearance:icon_rev'").fetchone()
    try:
        rev = max(ICON_ASSET_REV, int(row_r["value"])) if row_r and row_r["value"] else ICON_ASSET_REV
    except (TypeError, ValueError):
        rev = ICON_ASSET_REV
    return {
        "icon_preset": DEFAULT_ICON_PRESET,
        "has_avatar": False,
        "icon_rev": rev,
        "icon_url": f"/icon-active?v={rev}",
        "presets": [{**p, "preview_url": f"/static/icons/{p['id']}-180.png"} for p in ICON_PRESET_META],
    }


def write_appearance_preset(
    conn: sqlite3.Connection,
    runtime_assets_dir: Path,
    preset: str = DEFAULT_ICON_PRESET,
    *,
    default_preset: str = DEFAULT_ICON_PRESET,
) -> Dict[str, Any]:
    """Backwards-compatible no-op: Steer uses a single permanent app icon (Heading Sweep)."""
    _ = preset
    return read_appearance_state(conn, runtime_assets_dir, default_preset=default_preset)
