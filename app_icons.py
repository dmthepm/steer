#!/usr/bin/env python3
"""app_icons.py: High-craft geometric SVG app icons and pre-rendered PNG preset loader."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

STATIC_ICONS_SUBDIR = Path("icons")
DEFAULT_ICON_PRESET = "obsidian"
MAX_LEGACY_AVATAR_BYTES = 2 * 1024 * 1024
MAX_PRESET_PNG_BYTES = 512 * 1024

ICON_PRESET_META: Tuple[Dict[str, str], ...] = (
    {"id": "obsidian", "name": "Obsidian", "tagline": "Obsidian Minimal", "bg": "#111113", "accent": "#F59E0B"},
    {"id": "twilight", "name": "Twilight", "tagline": "Kyoto Compass Helm", "bg": "#151728", "accent": "#E7B868"},
    {"id": "forest", "name": "Forest", "tagline": "Forest Sanctuary Helm", "bg": "#12241D", "accent": "#52B788"},
    {"id": "ceramic", "name": "Ceramic", "tagline": "Sunlit Ceramic", "bg": "#C85A32", "accent": "#FAF6EE"},
    {"id": "paper", "name": "Paper", "tagline": "Studio Paper", "bg": "#FAF7F2", "accent": "#C85A32"},
)
VALID_PRESETS = frozenset(item["id"] for item in ICON_PRESET_META)
VALID_ICON_SELECTIONS = VALID_PRESETS | frozenset({"avatar"})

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


def load_legacy_avatar(runtime_assets_dir: Path) -> Optional[Tuple[bytes, str]]:
    data = _read_dir_file_safe(Path(runtime_assets_dir), "avatar.jpg", MAX_LEGACY_AVATAR_BYTES)
    if data is not None:
        return (data, "image/jpeg")
    return None


def resolve_active_icon(
    preset: str,
    runtime_assets_dir: Path,
    *,
    size: int = 180,
    prefer_svg: bool = False,
    static_dir: Optional[Path] = None,
) -> Tuple[bytes, str]:
    """Resolve active icon bytes + Content-Type for curated presets or legacy avatar."""
    sel = str(preset or DEFAULT_ICON_PRESET).strip().lower()
    if sel == "avatar":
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
    has_avatar = load_legacy_avatar(runtime_assets_dir) is not None
    if preset == "avatar" and not has_avatar:
        preset = default_p
    elif preset not in VALID_ICON_SELECTIONS:
        # Legacy 'custom' or any unknown value falls back cleanly to the default preset.
        preset = default_p
    try:
        rev = max(1, int(row_r["value"])) if row_r and row_r["value"] else 1
    except (TypeError, ValueError):
        rev = 1
    return {
        "icon_preset": preset,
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
    if key == "avatar" and load_legacy_avatar(runtime_assets_dir) is None:
        raise ValueError("no legacy avatar.jpg present")
    cur = read_appearance_state(conn, runtime_assets_dir, default_preset=default_preset)
    new_rev = cur["icon_rev"] + 1
    with conn:
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('appearance:icon_preset', ?)", (key,))
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('appearance:icon_rev', ?)", (str(new_rev),))
    return read_appearance_state(conn, runtime_assets_dir, default_preset=default_preset)
