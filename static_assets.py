"""Strict allowlisted static asset registry and containment-verified loader for Steer PWA."""

from __future__ import annotations

import errno
import gzip
import hashlib
import html
import json
import os
import re
import stat
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import app_icons
import steer_config

STATIC_DIR = Path(__file__).resolve().parent / "static"
SHARED_DIR = Path(__file__).resolve().parent / "shared"
SHARED_ICON_NAME_RE = re.compile(r"^[a-z0-9-]+\.svg$")
MAX_STATIC_ASSET_BYTES = 2 * 1024 * 1024

MEDIA_SANDBOX_CSP = (
    "sandbox; default-src 'none'; style-src 'unsafe-inline'; "
    "img-src data:; font-src data:; frame-ancestors 'self'"
)

# Self-hosted CSP for the Steer HTML shell: allows /static/css/*.css and /static/js/*.js,
# inline handlers/styles already used by Steer, and blob/data URLs for lightbox PNG export;
# zero external CDNs, zero unsafe-eval.
APP_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "media-src 'self' blob:; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "frame-src 'self'; "
    "worker-src 'self'; "
    "manifest-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'self'"
)

# Strictest CSP for direct navigation to static CSS/JS files (does not affect <link>/<script src>).
STATIC_ASSET_CSP = "default-src 'none'"

ICON_SVG = app_icons.ICON_SVGS[app_icons.DEFAULT_ICON_PRESET]

MANIFEST_JSON = json.dumps(
    {
        "name": "Steer",
        "short_name": "Steer",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#0B0B0C",
        "theme_color": "#0B0B0C",
        "icons": [
            {"src": "/icon-180.png", "sizes": "180x180", "type": "image/png", "purpose": "any"},
            {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
            {"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any"},
        ],
    },
    indent=2,
)

STATIC_CSS_ROUTES: Tuple[str, ...] = (
    "/static/css/tokens.css",
    "/static/css/components.css",
    "/static/css/themes.css",
)

THEME_BOOT_JS_ROUTE = "/static/js/theme_boot.js"

STATIC_BODY_JS_ROUTES: Tuple[str, ...] = (
    "/static/js/owner_chip.js",
    "/static/js/state.js",
    "/static/js/primitives.js",
    "/static/js/ui_helpers.js",
    "/static/js/undo.js",
    "/static/js/decided.js",
    "/static/js/dump_delivery.js",
    "/static/js/offline.js",
    "/static/js/release_strip.js",
    "/static/js/deck.js",
    "/static/js/detail.js",
    "/static/js/lightbox.js",
    "/static/js/api.js",
    "/static/js/catchup.js",
    "/static/js/system.js",
    "/static/js/focus_projects.js",
    "/static/js/focus_sheet.js",
    "/static/js/routines.js",
    "/static/js/playbooks.js",
    "/static/js/setup_rows.js",
    "/static/js/stuck_deliveries.js",
    "/static/js/message_team.js",
    "/static/js/context_composer.js",
    "/static/js/reply_dock.js",
    "/static/js/activity.js",
    "/static/js/settings.js",
    "/static/js/mix_photos.js",
    "/static/js/mix_photo_remove.js",
    "/static/js/reader_markdown.js",
    "/static/js/feed_feedback.js",
    "/static/js/reading_mix.js",
    "/static/js/app.js",
)

# Explicit hardcoded allowlist mapping exact /static/<asset> routes to
# (relative Path inside static/, exact Content-Type).
# index.html, login.html, and sw.js are intentionally excluded here and served only on /, /sw.js.
STATIC_ASSETS: Dict[str, Tuple[Path, str]] = {
    "/static/css/tokens.css": (Path("css/tokens.css"), "text/css; charset=utf-8"),
    "/static/css/components.css": (Path("css/components.css"), "text/css; charset=utf-8"),
    "/static/css/themes.css": (Path("css/themes.css"), "text/css; charset=utf-8"),
    "/static/js/theme_boot.js": (Path("js/theme_boot.js"), "application/javascript; charset=utf-8"),
    "/static/js/state.js": (Path("js/state.js"), "application/javascript; charset=utf-8"),
    "/static/js/primitives.js": (Path("js/primitives.js"), "application/javascript; charset=utf-8"),
    "/static/js/ui_helpers.js": (Path("js/ui_helpers.js"), "application/javascript; charset=utf-8"),
    "/static/js/undo.js": (Path("js/undo.js"), "application/javascript; charset=utf-8"),
    "/static/js/release_strip.js": (Path("js/release_strip.js"), "application/javascript; charset=utf-8"),
    "/static/js/decided.js": (Path("js/decided.js"), "application/javascript; charset=utf-8"),
    "/static/js/dump_delivery.js": (Path("js/dump_delivery.js"), "application/javascript; charset=utf-8"),
    "/static/js/offline.js": (Path("js/offline.js"), "application/javascript; charset=utf-8"),
    "/static/js/deck.js": (Path("js/deck.js"), "application/javascript; charset=utf-8"),
    "/static/js/detail.js": (Path("js/detail.js"), "application/javascript; charset=utf-8"),
    "/static/js/lightbox.js": (Path("js/lightbox.js"), "application/javascript; charset=utf-8"),
    "/static/js/api.js": (Path("js/api.js"), "application/javascript; charset=utf-8"),
    "/static/js/catchup.js": (Path("js/catchup.js"), "application/javascript; charset=utf-8"),
    "/static/js/system.js": (Path("js/system.js"), "application/javascript; charset=utf-8"),
    "/static/js/focus_projects.js": (Path("js/focus_projects.js"), "application/javascript; charset=utf-8"),
    "/static/js/focus_sheet.js": (Path("js/focus_sheet.js"), "application/javascript; charset=utf-8"),
    "/static/js/routines.js": (Path("js/routines.js"), "application/javascript; charset=utf-8"),
    "/static/js/playbooks.js": (Path("js/playbooks.js"), "application/javascript; charset=utf-8"),
    "/static/js/owner_chip.js": (Path("js/owner_chip.js"), "application/javascript; charset=utf-8"),
    "/static/js/setup_rows.js": (Path("js/setup_rows.js"), "application/javascript; charset=utf-8"),
    "/static/js/stuck_deliveries.js": (Path("js/stuck_deliveries.js"), "application/javascript; charset=utf-8"),
    "/static/js/message_team.js": (Path("js/message_team.js"), "application/javascript; charset=utf-8"),
    "/static/js/context_composer.js": (Path("js/context_composer.js"), "application/javascript; charset=utf-8"),
    "/static/js/reply_dock.js": (Path("js/reply_dock.js"), "application/javascript; charset=utf-8"),
    "/static/js/activity.js": (Path("js/activity.js"), "application/javascript; charset=utf-8"),
    "/static/js/settings.js": (Path("js/settings.js"), "application/javascript; charset=utf-8"),
    "/static/js/mix_photos.js": (Path("js/mix_photos.js"), "application/javascript; charset=utf-8"),
    "/static/js/mix_photo_remove.js": (Path("js/mix_photo_remove.js"), "application/javascript; charset=utf-8"),
    "/static/js/reader_markdown.js": (Path("js/reader_markdown.js"), "application/javascript; charset=utf-8"),
    "/static/js/feed_feedback.js": (Path("js/feed_feedback.js"), "application/javascript; charset=utf-8"),
    "/static/js/reading_mix.js": (Path("js/reading_mix.js"), "application/javascript; charset=utf-8"),
    "/static/js/app.js": (Path("js/app.js"), "application/javascript; charset=utf-8"),
}

STATIC_ICON_ASSETS: Dict[str, Tuple[Path, str]] = {
    f"/static/icons/{preset}-{sz}.png": (Path(f"icons/{preset}-{sz}.png"), "image/png")
    for preset in sorted(app_icons.VALID_PRESETS)
    for sz in (180, 512)
}


# D441: the served shell stamps each stylesheet, script and the shared core with ?v=<content hash>.
# A stamped URL names one exact file body, so the browser and the service worker may keep it for good
# and a launch needs no round trip per asset; a release changes the stamps, never a body behind a URL.
SHELL_CORE_ROUTE = "/shared/steer_core.js"
IMMUTABLE_CACHE_CONTROL = "private, max-age=31536000, immutable"
_SHELL_ASSET_REF_RE = re.compile(
    r'(?P<attr>\b(?:src|href)=")(?P<route>/static/(?:css|js)/[A-Za-z0-9_.-]+|/shared/steer_core\.js)"'
)
SHELL_CONFIG_TAG = '<script src="/config.js"></script>'

GZIP_MIN_BYTES = 1024
_GZIP_CONTENT_TYPES = ("text/", "application/javascript", "application/json", "image/svg+xml")
_GZIP_MEMO_MAX = 96
_gzip_memo: Dict[str, bytes] = {}


def compute_etag(data: bytes) -> str:
    return f'"{hashlib.sha256(data).hexdigest()[:16]}"'


def content_version(data: bytes) -> str:
    """The ?v= stamp for a body: the hash its ETag carries, so a client can check the bytes it was given."""
    return compute_etag(data).strip('"')


def variant_etag(etag: str, *, gzipped: bool) -> str:
    """A strong ETag names one exact byte sequence, so the gzip representation gets its own."""
    return f'{etag[:-1]}-gzip"' if gzipped and etag.endswith('"') else etag


def accepts_gzip(accept_encoding: str) -> bool:
    """True when the Accept-Encoding header lists gzip with a non-zero weight."""
    for part in (accept_encoding or "").split(","):
        token, _, params = part.strip().partition(";")
        if token.strip().lower() != "gzip":
            continue
        weight = params.strip().lower().replace(" ", "")
        if weight.startswith("q="):
            try:
                return float(weight[2:]) > 0
            except ValueError:
                return False
        return True
    return False


def gzip_body(body: bytes, content_type: str, *, memo_key: Optional[str] = None) -> Optional[bytes]:
    """Gzip a text body, or None when it is small, not text, or would not shrink.

    memo_key (a content hash) keeps one packed copy per static file body between requests.
    """
    if len(body) < GZIP_MIN_BYTES or not (content_type or "").startswith(_GZIP_CONTENT_TYPES):
        return None
    if memo_key is not None:
        hit = _gzip_memo.get(memo_key)
        if hit is not None:
            return hit
    packed = gzip.compress(body, compresslevel=6, mtime=0)
    if len(packed) >= len(body):
        return None
    if memo_key is not None:
        if len(_gzip_memo) >= _GZIP_MEMO_MAX:
            _gzip_memo.clear()
        _gzip_memo[memo_key] = packed
    return packed


def etag_matches(if_none_match: str, etag: str) -> bool:
    raw = (if_none_match or "").strip()
    if not raw:
        return False
    if raw == "*":
        return True
    for part in raw.split(","):
        tok = part.strip()
        if tok.startswith("W/"):
            tok = tok[2:].strip()
        if tok == etag:
            return True
    return False


def _read_contained_file(
    rel_path: Path,
    *,
    base_dir: Optional[Path] = None,
    max_bytes: int = MAX_STATIC_ASSET_BYTES,
) -> bytes:
    """Read a regular non-symlink file strictly contained inside base_dir via dir_fd walk + O_NONBLOCK."""
    raw_str = str(rel_path)
    if not raw_str or "\\" in raw_str or "\x00" in raw_str or rel_path.is_absolute():
        raise ValueError("invalid static relative path")
    parts = rel_path.parts
    if not parts or any(p in ("", ".", "..") for p in parts):
        raise ValueError("invalid static path component")

    base = base_dir if base_dir is not None else STATIC_DIR
    dir_flags = (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )
    leaf_flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )

    try:
        cur_fd = os.open(str(base), dir_flags)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise PermissionError("static base must be a non-symlink directory") from exc
        raise FileNotFoundError(f"static base missing: {base}") from exc

    leaf_fd = -1
    try:
        # Walk every intermediate directory component bound strictly to cur_fd (zero TOCTOU).
        for seg in parts[:-1]:
            try:
                next_fd = os.open(seg, dir_flags, dir_fd=cur_fd)
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise PermissionError(f"refusing symlink or non-dir in static tree: {rel_path}") from exc
                raise FileNotFoundError(f"static directory missing: {rel_path}") from exc
            os.close(cur_fd)
            cur_fd = next_fd

        # Open leaf strictly relative to cur_fd with O_NOFOLLOW | O_NONBLOCK so FIFOs never block.
        try:
            leaf_fd = os.open(parts[-1], leaf_flags, dir_fd=cur_fd)
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.EISDIR, errno.ENXIO):
                raise PermissionError(f"refusing non-regular or symlink static asset: {rel_path}") from exc
            raise FileNotFoundError(f"static asset missing: {rel_path}") from exc

        fst = os.fstat(leaf_fd)
        if not stat.S_ISREG(fst.st_mode):
            raise PermissionError(f"static asset is not a regular file: {rel_path}")
        if fst.st_size > max_bytes:
            raise PermissionError(f"static asset exceeds size limit: {rel_path}")

        chunks = []
        total = 0
        while True:
            chunk = os.read(leaf_fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise PermissionError(f"static asset exceeds size limit: {rel_path}")
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        if leaf_fd >= 0:
            os.close(leaf_fd)
        if cur_fd >= 0:
            os.close(cur_fd)


def read_static_asset(
    route_path: str,
    *,
    base_dir: Optional[Path] = None,
) -> Optional[Tuple[bytes, str, str]]:
    """Return (bytes, content_type, etag) strictly for exact allowlisted /static/* routes."""
    entry = STATIC_ASSETS.get(route_path) or STATIC_ICON_ASSETS.get(route_path)
    if entry is None:
        return None
    rel_path, content_type = entry
    data = _read_contained_file(rel_path, base_dir=base_dir)
    return data, content_type, compute_etag(data)


def read_shared_asset(
    route_path: str,
    *,
    shared_dir: Optional[Path] = None,
) -> Optional[Tuple[bytes, str, str]]:
    """Return (bytes, content_type, etag) for allowlisted /shared/icons/<name>.svg or /shared/steer_core.js."""
    base = shared_dir if shared_dir is not None else SHARED_DIR
    if route_path == "/shared/steer_core.js":
        data = _read_contained_file(Path("steer_core.js"), base_dir=base)
        return data, "application/javascript; charset=utf-8", compute_etag(data)
    if route_path.startswith("/shared/icons/"):
        fname = route_path[len("/shared/icons/"):]
        if not SHARED_ICON_NAME_RE.fullmatch(fname):
            return None
        data = _read_contained_file(Path("icons") / fname, base_dir=base)
        return data, "image/svg+xml; charset=utf-8", compute_etag(data)
    return None


# D455: one short name for the shell a page runs on (index.html plus every stylesheet and script it loads).
# The served page carries it as <html data-shell>, and each live state answer names the one on disk now, so a
# page left open across an install can tell that the files it loaded are no longer the ones being served.
SHELL_REV_RE = re.compile(r"^[0-9a-f]{16}$")
_SHELL_HTML_OPEN = '<html lang="en">'
_shell_rev_memo: Dict[Tuple[str, str], Tuple[Tuple[Tuple[int, int, int], ...], str]] = {}


def shell_rev(*, base_dir: Optional[Path] = None, shared_dir: Optional[Path] = None) -> str:
    """Content hash of the shell files as they are on disk now, or "" when one cannot be read.

    Recomputed only when a file's mtime, size or inode changes, so a state request costs a few stats.
    """
    base = Path(base_dir) if base_dir is not None else STATIC_DIR
    shared = Path(shared_dir) if shared_dir is not None else (base.parent / "shared" if base_dir is not None else SHARED_DIR)
    routes = (THEME_BOOT_JS_ROUTE, *STATIC_CSS_ROUTES, *STATIC_BODY_JS_ROUTES)
    files = [("/", Path("index.html"), base)]
    files += [(route, STATIC_ASSETS[route][0], base) for route in routes]
    files.append(("/shared/steer_core.js", Path("steer_core.js"), shared))
    try:
        sig = []
        for _route, rel, root in files:
            st = os.stat(root / rel)
            sig.append((st.st_mtime_ns, st.st_size, st.st_ino))
        key = (str(base), str(shared))
        held = _shell_rev_memo.get(key)
        if held is not None and held[0] == tuple(sig):
            return held[1]
        digest = hashlib.sha256()
        for route, rel, root in files:
            digest.update(route.encode("utf-8") + b"\0" + hashlib.sha256(_read_contained_file(rel, base_dir=root)).digest())
    except (PermissionError, ValueError, OSError):
        return ""
    rev = digest.hexdigest()[:16]
    _shell_rev_memo[key] = (tuple(sig), rev)
    return rev


def _render_quick_tags_html(cfg: Optional[Dict[str, Any]] = None) -> str:
    active = cfg if cfg is not None else steer_config.get_config()
    buttons = []
    for ws in active.get("workspaces") or []:
        wid = html.escape(str(ws.get("id") or ""), quote=True)
        label = html.escape(str(ws.get("label") or wid), quote=False)
        if wid:
            buttons.append(f'          <button class="qtag" type="button" data-owner="{wid}">{label}</button>')
    return "\n".join(buttons)


def _safe_js_json(obj: Any) -> str:
    return (
        json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def render_index_html(
    cfg: Optional[Dict[str, Any]] = None,
    *,
    base_dir: Optional[Path] = None,
    quick_tags: bool = True,
) -> bytes:
    """Render index.html with the shell stamp and the active workspace quick-tag buttons injected server-side."""
    raw = _read_contained_file(Path("index.html"), base_dir=base_dir).decode("utf-8")
    rev = shell_rev(base_dir=base_dir)
    if rev:
        raw = raw.replace(_SHELL_HTML_OPEN, f'<html lang="en" data-shell="{rev}">', 1)
    placeholder = '<div class="quick-tags" id="dumpQuickTags"></div>'
    if quick_tags and placeholder in raw:
        buttons = _render_quick_tags_html(cfg)
        replacement = (
            f'<div class="quick-tags" id="dumpQuickTags">\n{buttons}\n        </div>'
            if buttons
            else placeholder
        )
        raw = raw.replace(placeholder, replacement, 1)
    return raw.encode("utf-8")


def asset_version(
    route_path: str,
    *,
    base_dir: Optional[Path] = None,
    shared_dir: Optional[Path] = None,
) -> Optional[str]:
    """The ?v= stamp for a shell asset route: its content hash, or None when it cannot be read."""
    try:
        res = (
            read_static_asset(route_path, base_dir=base_dir)
            if route_path.startswith("/static/")
            else read_shared_asset(route_path, shared_dir=shared_dir)
        )
    except (FileNotFoundError, PermissionError, ValueError, OSError):
        return None
    return res[2].strip('"') if res else None


def is_current_asset_version(version: str, etag: str) -> bool:
    return bool(version) and version == etag.strip('"')


def boot_config_js(*, demo_mode: bool = False) -> bytes:
    """The body of /config.js: only what the shell needs before this open's sign-in is confirmed.

    The device keeps this file with the shell and runs it before the server has been asked anything, so it
    names no owner, host or workspace. Those arrive with the first /api/state answer (``config``).
    """
    return f"window.__STEER_BOOT_CONFIG__ = {_safe_js_json({'demo_mode': bool(demo_mode)})};\n".encode("utf-8")


def render_shell_html(
    *,
    base_dir: Optional[Path] = None,
    shared_dir: Optional[Path] = None,
    config_version: str = "",
) -> bytes:
    """The shell as served on /: index.html with stamped asset URLs, and nothing about this installation.

    The service worker keeps this page and answers the next open with it before the server is asked, so it
    is the same for every owner: no workspace tags, no mode banner. Both paint from the first state answer.
    ``config_version`` stamps /config.js the same way, so the shell names every file it boots from by content.
    """
    raw = render_index_html(base_dir=base_dir, quick_tags=False).decode("utf-8")
    if config_version and re.fullmatch(r"[0-9a-f]{16}", config_version):
        raw = raw.replace(SHELL_CONFIG_TAG, f'<script src="/config.js?v={config_version}"></script>', 1)

    def _stamp(match: "re.Match[str]") -> str:
        version = asset_version(match.group("route"), base_dir=base_dir, shared_dir=shared_dir)
        suffix = f"?v={version}" if version else ""
        return f'{match.group("attr")}{match.group("route")}{suffix}"'

    return _SHELL_ASSET_REF_RE.sub(_stamp, raw).encode("utf-8")


def read_index_html(*, base_dir: Optional[Path] = None) -> bytes:
    return _read_contained_file(Path("index.html"), base_dir=base_dir)


def read_login_html(*, base_dir: Optional[Path] = None) -> bytes:
    return _read_contained_file(Path("login.html"), base_dir=base_dir)


def read_sw_js(*, base_dir: Optional[Path] = None) -> bytes:
    return _read_contained_file(Path("sw.js"), base_dir=base_dir)


def _indent_block(text: str, spaces: int = 4) -> str:
    prefix = " " * spaces
    return "\n".join((prefix + line) if line else "" for line in text.splitlines()) + "\n"


def load_combined_frontend_html(*, base_dir: Optional[Path] = None, cfg: Optional[Dict[str, Any]] = None) -> str:
    """Read-only helper combining index.html with modular CSS/JS assets for test inspection."""
    active_cfg = cfg if cfg is not None else steer_config.get_config()
    html_text = render_index_html(active_cfg, base_dir=base_dir).decode("utf-8")
    html_text = html_text.replace('  <script src="/config.js"></script>\n', "", 1)

    boot_res = read_static_asset(THEME_BOOT_JS_ROUTE, base_dir=base_dir)
    if boot_res is None:
        raise FileNotFoundError(THEME_BOOT_JS_ROUTE)
    boot_js = _indent_block(boot_res[0].decode("utf-8"), 4)
    boot_tag = f'<script src="{THEME_BOOT_JS_ROUTE}"></script>'
    if boot_tag not in html_text:
        raise ValueError("index.html missing theme_boot script tag")
    html_text = html_text.replace(boot_tag, f"<script>\n{boot_js}  </script>", 1)

    css_parts = []
    css_tags = []
    for route in STATIC_CSS_ROUTES:
        res = read_static_asset(route, base_dir=base_dir)
        if res is None:
            raise FileNotFoundError(route)
        css_parts.append(_indent_block(res[0].decode("utf-8"), 4))
        css_tags.append(f'  <link rel="stylesheet" href="{route}" />')
    css_block = "\n".join(css_tags)
    if css_block not in html_text:
        raise ValueError("index.html missing expected stylesheet links")
    combined_css = "\n".join(css_parts)
    html_text = html_text.replace(css_block, f"  <style>\n{combined_css}  </style>", 1)

    boot_cfg_js = (
        f"var __STEER_BOOT_CONFIG__ = {_safe_js_json(steer_config.client_config_payload(active_cfg))};\n"
    )
    js_parts = [_indent_block(boot_cfg_js, 4)]
    js_tags = []
    for route in STATIC_BODY_JS_ROUTES:
        res = read_static_asset(route, base_dir=base_dir)
        if res is None:
            raise FileNotFoundError(route)
        js_parts.append(_indent_block(res[0].decode("utf-8"), 4))
        js_tags.append(f'  <script src="{route}"></script>')
    js_block = "\n".join(js_tags)
    if js_block not in html_text:
        raise ValueError("index.html missing expected body script tags")
    combined_js = "\n".join(js_parts)
    html_text = html_text.replace(js_block, f"  <script>\n{combined_js}  </script>", 1)
    return html_text
