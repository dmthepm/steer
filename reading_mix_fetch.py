#!/usr/bin/env python3
"""Zero-dependency, SSRF-safe RSS/Atom fetcher and clean Markdown extractor for Steer's Queue-Zero Mix."""

from __future__ import annotations

import argparse
import datetime as dt
import email.utils
import fcntl
import hashlib
import html
import html.parser
import http.client
import ipaddress
import json
import os
import re
import socket
import sqlite3
import ssl
import stat
import sys
import tempfile
import threading
import time
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple
from urllib.parse import quote, unquote, urljoin, urlsplit

import balance_deck
import reading_images
from mix_photos import PhotoStoreError, _open_dir_nofollow
import steer_paths

USER_AGENT = "steer-reading-mix/1.0"
CONFIG_MAX_BYTES = 1 * 1024 * 1024
FEED_MAX_BYTES = 2 * 1024 * 1024
ARTICLE_MAX_BYTES = 1 * 1024 * 1024
DEFAULT_TIMEOUT_SEC = 10.0
DEFAULT_MAX_REDIRECTS = 3
DEFAULT_MAX_ARTICLE_FETCHES = 20
DEFAULT_MIN_FULLTEXT_CHARS = 600
DEFAULT_MIN_WORDS = 300
DEFAULT_MAX_PER_SOURCE = 4
DEFAULT_MAX_ACTIVE_ITEMS = 30
DEFAULT_MAX_TOTAL_ITEMS = 60
DEFAULT_SEEN_RETENTION_HOURS = 48.0
DEFAULT_MIN_UNSEEN = 10
DEFAULT_MAX_AGE_HOURS = 12.0
IMAGE_FETCH_FLAG = "STEER_READING_IMAGES"
MAX_IMAGE_REQUESTS = 60  # every GET counts, redirects included
MAX_PICTURE_SOURCES = 8
MAX_IMAGE_RUN_BYTES = 40 * 1024 * 1024
IMAGE_TIMEOUT = 8.0

# Blocked IPv4 special-use ranges (RFC 6598 CGNAT /10 and RFC 2544 benchmarking /15), encoded numerically.
_BLOCKED_IPV4_NETS: Tuple[ipaddress.IPv4Network, ...] = (
    ipaddress.IPv4Network((0x64400000, 10)),  # RFC 6598 shared/CGNAT
    ipaddress.IPv4Network((0xC6120000, 15)),  # RFC 2544 benchmarking
)
# Blocked IPv6 translation and special-use prefixes.
# Note: custom operator-defined NAT64 prefixes (outside RFC 6052/8215) cannot be detected from
# address syntax alone and must be blocked at the host/network egress layer.
_BLOCKED_IPV6_NETS: Tuple[ipaddress.IPv6Network, ...] = (
    ipaddress.IPv6Network("64:ff9b::/96"),      # RFC 6052 well-known NAT64
    ipaddress.IPv6Network("64:ff9b:1::/48"),    # RFC 8215 local-use NAT64
    ipaddress.IPv6Network("2002::/16"),         # RFC 3056 6to4
    ipaddress.IPv6Network("2001::/32"),         # RFC 4380 Teredo
    ipaddress.IPv6Network("::ffff:0:0/96"),     # IPv4-mapped IPv6
    ipaddress.IPv6Network("::ffff:0:0:0/96"),   # RFC 2765 IPv4-translated IPv6
    ipaddress.IPv6Network("100::/64"),          # RFC 6666 discard-only
    ipaddress.IPv6Network("2001:db8::/32"),     # RFC 3849 documentation
    ipaddress.IPv6Network("2001:10::/28"),      # RFC 4843 ORCHID
    ipaddress.IPv6Network("2001:20::/28"),      # RFC 7343 ORCHIDv2
)
_XML_UNSAFE_DECL_RE = re.compile(r"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_SLUG_BAD_RE = re.compile(r"[^a-z0-9._-]+")
_WS_RE = re.compile(r"\s+")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")

DEFAULT_CONFIG_DIR = Path.home() / ".config" / "steer" / "reading"
DEFAULT_STATE_DIR = steer_paths.state_dir()


class ConfigError(ValueError):
    """Raised when a local reading config file is untrusted or malformed."""


class SSRFBlockedError(ValueError):
    """Raised when a URL, resolved IP, or redirect target violates the SSRF boundary."""


class FetchError(RuntimeError):
    """Raised when a remote HTTP/HTTPS fetch fails or exceeds limits."""


# ---- Descriptor-safe private file reading ----

def _read_private_bytes(path: Path, max_bytes: int = CONFIG_MAX_BYTES) -> bytes:
    """Read a regular user-owned file not writable by group/others; reject symlinks on dir or file."""
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    cloexec = getattr(os, "O_CLOEXEC", 0)
    nonblock = getattr(os, "O_NONBLOCK", 0)
    try:
        dir_fd = os.open(str(path.parent), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | nofollow | cloexec)
    except OSError as exc:
        raise ConfigError(f"cannot open parent directory for {path.name}: {exc.strerror or exc}") from None
    try:
        try:
            fd = os.open(path.name, os.O_RDONLY | nofollow | nonblock | cloexec, dir_fd=dir_fd)
        except OSError as exc:
            raise ConfigError(f"cannot open {path.name}: {exc.strerror or exc}") from None
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise ConfigError(f"{path.name} must be a regular file")
            if st.st_uid != os.getuid():
                raise ConfigError(f"{path.name} must be owned by current user")
            if st.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
                raise ConfigError(f"{path.name} must not be group- or world-writable")
            if st.st_size > max_bytes:
                raise ConfigError(f"{path.name} exceeds {max_bytes} byte limit")
            chunks: List[bytes] = []
            total = 0
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise ConfigError(f"{path.name} exceeds {max_bytes} byte limit")
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            os.close(fd)
    finally:
        os.close(dir_fd)


def _humanize_slug(slug: str) -> str:
    parts = [p for p in re.split(r"[-_.]+", slug.strip()) if p]
    return " ".join(p.capitalize() for p in parts)[: balance_deck.FEED_ITEM_SOURCE_MAX] or "Feed"


def publication_name(source_key: str, label: str = "", feed_title: str = "") -> str:
    fallback = {"every_to": "Every", "jvns": "Julia Evans"}.get(source_key) or _humanize_slug(source_key)
    # Subscriber-specific feed titles may append an email address in parentheses.
    title, sep, suffix = feed_title.rpartition(" (")
    if sep and "@" in suffix and suffix.endswith(")"):
        feed_title = title
    if source_key == "stratechery_free":
        feed_title = feed_title.removesuffix(" by Ben Thompson")
    name = " ".join((label or feed_title or fallback).split())
    parts = name.split()
    while len(parts) > 1 and parts[-1].lower() in {"free", "best", "rss", "feed"}:
        parts.pop()
        if len(parts) > 1 and parts[-1] in {"-", "–", "—", "|", ":"}:
            parts.pop()
    return " ".join(parts)[:balance_deck.FEED_ITEM_SOURCE_MAX]


def _clean_slug(raw: str) -> str:
    s = _SLUG_BAD_RE.sub("-", raw.strip().lower()).strip("._-")
    if not s or not s[0].isalnum():
        s = "src-" + s
    return s[:24].rstrip("._-") or "src"


def load_sources_config(config_dir: Path) -> List[Dict[str, Any]]:
    """Load and validate sources.toml from config_dir ([pinned] and [discovery] buckets)."""
    src_path = Path(config_dir) / "sources.toml"
    raw = _read_private_bytes(src_path, CONFIG_MAX_BYTES)
    try:
        parsed = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"invalid sources.toml: {exc}") from None
    if not isinstance(parsed, dict):
        raise ConfigError("sources.toml must decode to a table")

    sources: List[Dict[str, Any]] = []
    seen_urls: Set[str] = set()
    for bucket in ("pinned", "discovery"):
        tbl = parsed.get(bucket)
        if tbl is None:
            continue
        if not isinstance(tbl, dict):
            raise ConfigError(f"[{bucket}] must be a table")
        for key, val in tbl.items():
            if not isinstance(key, str) or not key.strip():
                continue
            label = ""
            tags: List[str] = []
            if isinstance(val, str):
                url_raw = val
            elif isinstance(val, dict):
                url_raw = val.get("url")
                if isinstance(val.get("label"), str) and val["label"].strip():
                    label = val["label"].strip()[: balance_deck.FEED_ITEM_SOURCE_MAX]
                if isinstance(val.get("tags"), list):
                    tags = [str(t).strip()[: balance_deck.FEED_ITEM_TAG_MAX] for t in val["tags"] if isinstance(t, str) and t.strip()][:6]
            else:
                continue
            clean_url = balance_deck.sanitize_feed_url(url_raw)
            if not clean_url or clean_url in seen_urls:
                continue
            seen_urls.add(clean_url)
            sources.append({
                "key": _clean_slug(key),
                "label": label,
                "url": clean_url,
                "bucket": bucket,
                "tags": tags,
            })
    return sources


def load_taste_profile(config_dir: Path) -> Dict[str, List[str]]:
    """Load optional taste.md (refusing symlinks/loose perms if present) into interest & skip keywords."""
    taste_path = Path(config_dir) / "taste.md"
    if not os.path.lexists(taste_path):
        return {"interests": [], "skips": []}
    raw = _read_private_bytes(taste_path, CONFIG_MAX_BYTES)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ConfigError(f"invalid UTF-8 in taste.md: {exc}") from None
    return parse_taste_md(text)


def parse_taste_md(text: str) -> Dict[str, List[str]]:
    """Extract lowercase interest terms and skip/mute phrases from taste.md."""
    interests: List[str] = []
    skips: List[str] = []
    mode = "interests"
    stop_words = {
        "about", "after", "again", "always", "avoid", "before", "being", "between", "build",
        "clear", "concrete", "every", "first", "human", "local", "never", "other", "plain",
        "prefer", "quiet", "really", "short", "small", "their", "there", "these", "thing",
        "things", "those", "topics", "using", "where", "which", "while", "without", "worth",
    }
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#"):
            hdr = line.lstrip("#").strip().lower()
            if any(w in hdr for w in ("skip", "mute", "avoid", "block", "never")):
                mode = "skips"
            elif any(w in hdr for w in ("interest", "lens", "craft", "core", "prefer", "like", "topic")):
                mode = "interests"
            else:
                mode = "neutral"
            continue
        if mode == "neutral" or not line.startswith(("-", "*")):
            continue
        body = line.lstrip("-* ").strip()
        # Split on colon/comma/semicolon to capture meaningful phrases
        lead = body.split(":", 1)[0].strip().lower()
        if mode == "skips":
            for seg in re.split(r"[,;/]+|\bor\b", body.lower()):
                phrase = re.sub(r"[^a-z0-9\s-]", " ", seg).strip()
                phrase = _WS_RE.sub(" ", phrase)
                if 4 <= len(phrase) <= 40:
                    skips.append(phrase)
        else:
            for tok in re.findall(r"[a-z][a-z0-9-]{3,24}", f"{lead} {body.lower()}"):
                if tok not in stop_words and tok not in interests:
                    interests.append(tok)
    return {"interests": interests[:60], "skips": list(dict.fromkeys(skips))[:40]}


# ---- SSRF-safe IP validation & IP-pinned HTTP/HTTPS fetcher ----

def validate_public_ip(ip_str: str) -> str:
    """Validate that ip_str is a globally routable public IP (blocking private, CGNAT, and IPv6 translation prefixes)."""
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        raise SSRFBlockedError(f"invalid IP address: {ip_str!r}") from None

    if isinstance(addr, ipaddress.IPv6Address):
        for net in _BLOCKED_IPV6_NETS:
            if addr in net:
                raise SSRFBlockedError(f"blocked IPv6 translation/special prefix: {ip_str}")

    if (
        addr.is_loopback
        or addr.is_private
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_unspecified
        or addr.is_reserved
        or not addr.is_global
    ):
        raise SSRFBlockedError(f"blocked non-public IP: {ip_str}")

    if isinstance(addr, ipaddress.IPv4Address):
        for net in _BLOCKED_IPV4_NETS:
            if addr in net:
                raise SSRFBlockedError(f"blocked special-use IPv4 range: {ip_str}")

    return str(addr)


def _remaining_or_raise(deadline: float) -> float:
    rem = deadline - time.monotonic()
    if rem <= 0:
        raise FetchError("request deadline exceeded")
    return rem


def _resolve_with_deadline(
    resolver: Callable[..., Sequence[Tuple[Any, ...]]],
    host: str,
    port: int,
    deadline: Optional[float],
) -> Sequence[Tuple[Any, ...]]:
    """Run DNS resolution bounded strictly by deadline so hung DNS cannot exceed the fetch budget."""
    if deadline is None:
        try:
            return resolver(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise FetchError(f"DNS lookup failed for {host}: {exc}") from None

    rem = _remaining_or_raise(deadline)
    box: Dict[str, Any] = {}

    def _worker() -> None:
        try:
            box["result"] = resolver(host, port, type=socket.SOCK_STREAM)
        except BaseException as exc:
            box["error"] = exc

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    t.join(timeout=rem)
    if t.is_alive():
        raise FetchError(f"DNS lookup timed out for {host}")
    if "error" in box:
        exc = box["error"]
        if isinstance(exc, OSError):
            raise FetchError(f"DNS lookup failed for {host}: {exc}") from None
        raise exc
    if time.monotonic() >= deadline:
        raise FetchError("request deadline exceeded")
    return box.get("result") or ()


_URL_SAFE = "/%!$&'()*+,;=:@-._~"


def resolve_and_validate_url(
    raw_url: str,
    *,
    resolver: Callable[..., Sequence[Tuple[Any, ...]]] = socket.getaddrinfo,
    deadline: Optional[float] = None,
) -> Tuple[str, str, str, int, str, int, str]:
    """Validate URL + resolve DNS + verify EVERY resolved IP is public.

    Returns (clean_url, scheme, hostname, port, pinned_ip, family, path_and_query).
    """
    clean_url = balance_deck.sanitize_feed_url(raw_url)
    if not clean_url:
        raise SSRFBlockedError("invalid or disallowed feed URL")
    parts = urlsplit(clean_url)
    scheme = parts.scheme.lower()
    host = parts.hostname or ""
    port = parts.port or (443 if scheme == "https" else 80)
    if not host or not (1 <= port <= 65535):
        raise SSRFBlockedError("invalid host or port")
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        raise SSRFBlockedError("invalid host") from None

    infos = _resolve_with_deadline(resolver, host, port, deadline)
    if not infos:
        raise FetchError(f"DNS returned no addresses for {host}")

    validated: List[Tuple[int, str]] = []
    for info in infos:
        fam = info[0]
        sockaddr = info[4]
        if fam not in (socket.AF_INET, socket.AF_INET6) or not sockaddr:
            continue
        ip_literal = str(sockaddr[0]).split("%", 1)[0]
        validate_public_ip(ip_literal)
        validated.append((fam, ip_literal))

    if not validated:
        raise SSRFBlockedError(f"no valid public IP resolved for {host}")

    pinned_family, pinned_ip = validated[0]
    # The request line is ASCII: percent-encode non-ASCII path and query bytes, keeping existing escapes.
    path = quote(parts.path or "/", safe=_URL_SAFE)
    if parts.query:
        path = f"{path}?{quote(parts.query, safe=_URL_SAFE + '?')}"
    return clean_url, scheme, host, port, pinned_ip, pinned_family, path


def _find_live_sockets(conn: Any, resp: Any = None) -> List[Any]:
    socks: List[Any] = []
    seen_ids = set()
    candidates = [
        getattr(conn, "sock", None),
        getattr(conn, "_live_sock", None),
        getattr(resp, "sock", None) if resp is not None else None,
        getattr(getattr(getattr(resp, "fp", None), "raw", None), "_sock", None) if resp is not None else None,
    ]
    for s in candidates:
        if s is not None and id(s) not in seen_ids:
            seen_ids.add(id(s))
            socks.append(s)
    return socks


def _set_live_sock_timeout(conn: Any, resp: Any, timeout_val: float) -> None:
    if hasattr(conn, "timeout"):
        conn.timeout = timeout_val
    for s in _find_live_sockets(conn, resp):
        if hasattr(s, "settimeout"):
            try:
                s.settimeout(timeout_val)
            except OSError:
                pass


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(
        self,
        host: str,
        port: int,
        *,
        pinned_ip: str,
        family: int,
        timeout: float,
        deadline: Optional[float] = None,
    ) -> None:
        super().__init__(host, port, timeout=timeout)
        self._pinned_ip = pinned_ip
        self._pinned_family = family
        self._deadline = deadline
        self._sock_lock = threading.Lock()
        self._live_sock: Optional[socket.socket] = None
        self._aborted = False

    def abort(self) -> None:
        with self._sock_lock:
            self._aborted = True
            s = self._live_sock
        if s is not None:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                s.close()
            except OSError:
                pass

    def connect(self) -> None:
        rem = _remaining_or_raise(self._deadline) if self._deadline is not None else self.timeout
        sock = socket.socket(self._pinned_family, socket.SOCK_STREAM)
        sock.settimeout(rem)
        with self._sock_lock:
            if self._aborted:
                sock.close()
                raise FetchError("request deadline exceeded")
            self._live_sock = sock
        try:
            sock.connect((self._pinned_ip, self.port))
        except Exception:
            sock.close()
            raise
        self.sock = sock


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(
        self,
        host: str,
        port: int,
        *,
        pinned_ip: str,
        family: int,
        timeout: float,
        context: ssl.SSLContext,
        deadline: Optional[float] = None,
    ) -> None:
        super().__init__(host, port, timeout=timeout, context=context)
        self._pinned_ip = pinned_ip
        self._pinned_family = family
        self._tls_ctx = context
        self._deadline = deadline
        self._sock_lock = threading.Lock()
        self._live_sock: Optional[socket.socket] = None
        self._aborted = False

    def abort(self) -> None:
        with self._sock_lock:
            self._aborted = True
            s = self._live_sock
        if s is not None:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                s.close()
            except OSError:
                pass

    def connect(self) -> None:
        rem = _remaining_or_raise(self._deadline) if self._deadline is not None else self.timeout
        raw_sock = socket.socket(self._pinned_family, socket.SOCK_STREAM)
        raw_sock.settimeout(rem)
        with self._sock_lock:
            if self._aborted:
                raw_sock.close()
                raise FetchError("request deadline exceeded")
            self._live_sock = raw_sock
        try:
            raw_sock.connect((self._pinned_ip, self.port))
            if self._deadline is not None:
                raw_sock.settimeout(_remaining_or_raise(self._deadline))
            wrapped = self._tls_ctx.wrap_socket(raw_sock, server_hostname=self.host)
            with self._sock_lock:
                if self._aborted:
                    wrapped.close()
                    raise FetchError("request deadline exceeded")
                self._live_sock = wrapped
            self.sock = wrapped
        except Exception:
            raw_sock.close()
            raise


def fetch_url(
    raw_url: str,
    *,
    max_bytes: int = FEED_MAX_BYTES,
    timeout: float = DEFAULT_TIMEOUT_SEC,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    resolver: Callable[..., Sequence[Tuple[Any, ...]]] = socket.getaddrinfo,
    connection_factory: Optional[Callable[..., Any]] = None,
    on_bytes: Optional[Callable[[int], None]] = None,
    image_request: bool = False,
    on_request: Optional[Callable[[], None]] = None,
) -> Tuple[str, bytes, str]:
    """Fetch a public HTTP/HTTPS URL with DNS-pinned sockets, strict redirect re-validation, and byte cap.

    ``on_request`` runs before every GET, redirects included, and may raise FetchError to stop.
    Returns (final_url, body_bytes, content_type).
    """
    current_url = raw_url
    ssl_ctx = ssl.create_default_context()
    deadline = time.monotonic() + max(float(timeout), 0.05)

    for hop in range(max_redirects + 1):
        if image_request and not _image_url(current_url):
            raise FetchError("unsuitable reading image URL")
        if on_request is not None:
            on_request()
        clean_url, scheme, host, port, pinned_ip, pinned_family, req_path = resolve_and_validate_url(
            current_url, resolver=resolver, deadline=deadline
        )
        hop_timeout = _remaining_or_raise(deadline)
        host_header = host if (scheme == "http" and port == 80) or (scheme == "https" and port == 443) else f"{host}:{port}"
        if ":" in host and not host.startswith("["):
            host_header = f"[{host}]" if ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)) else f"[{host}]:{port}"

        if connection_factory is not None:
            conn = connection_factory(
                scheme=scheme,
                host=host,
                port=port,
                pinned_ip=pinned_ip,
                family=pinned_family,
                timeout=hop_timeout,
                context=ssl_ctx,
            )
        elif scheme == "https":
            conn = _PinnedHTTPSConnection(
                host, port, pinned_ip=pinned_ip, family=pinned_family, timeout=hop_timeout, context=ssl_ctx, deadline=deadline
            )
        else:
            conn = _PinnedHTTPConnection(
                host, port, pinned_ip=pinned_ip, family=pinned_family, timeout=hop_timeout, deadline=deadline
            )

        resp: Any = None
        expired = threading.Event()

        def _on_deadline() -> None:
            expired.set()
            abort_fn = getattr(conn, "abort", None)
            if callable(abort_fn):
                try:
                    abort_fn()
                except Exception:
                    pass
            for s in _find_live_sockets(conn, resp):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except Exception:
                    pass
                try:
                    s.close()
                except Exception:
                    pass
            try:
                conn.close()
            except Exception:
                pass

        watchdog = threading.Timer(max(0.01, deadline - time.monotonic()), _on_deadline)
        watchdog.daemon = True
        watchdog.start()

        try:
            _set_live_sock_timeout(conn, None, _remaining_or_raise(deadline))
            conn.request(
                "GET",
                req_path,
                headers={
                    "Host": host_header,
                    "User-Agent": USER_AGENT,
                    "Accept": ("image/webp,image/png,image/jpeg,image/gif" if image_request else
                               "application/atom+xml, application/rss+xml, application/xml, text/xml, text/html;q=0.9, */*;q=0.5"),
                    "Accept-Encoding": "identity",
                    "Connection": "close",
                },
            )
            _set_live_sock_timeout(conn, None, _remaining_or_raise(deadline))
            resp = conn.getresponse()
            if expired.is_set():
                raise FetchError("request deadline exceeded")
            _remaining_or_raise(deadline)
            status = resp.status
            if status in (301, 302, 303, 307, 308):
                loc = resp.getheader("Location")
                resp.read(0)
                if not loc:
                    raise FetchError(f"redirect {status} missing Location header")
                if hop >= max_redirects:
                    raise FetchError(f"exceeded {max_redirects} redirects")
                try:
                    current_url = urljoin(clean_url, loc.strip())
                except ValueError:
                    raise FetchError(f"redirect {status} has an invalid Location") from None
                continue
            if status != 200:
                raise FetchError(f"HTTP {status} for {host}")

            cl_hdr = resp.getheader("Content-Length")
            if cl_hdr:
                try:
                    if int(cl_hdr) > max_bytes:
                        raise FetchError(f"response Content-Length exceeds {max_bytes} bytes")
                except ValueError:
                    pass

            chunks: List[bytes] = []
            total = 0
            read_fn = getattr(resp, "read1", None)
            if not callable(read_fn):
                read_fn = resp.read
            while True:
                rem_body = _remaining_or_raise(deadline)
                _set_live_sock_timeout(conn, resp, rem_body)
                chunk = read_fn(min(16384, max_bytes - total + 1))
                if on_bytes is not None:
                    on_bytes(len(chunk))
                if expired.is_set() or time.monotonic() >= deadline:
                    raise FetchError("request deadline exceeded")
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise FetchError(f"response exceeded {max_bytes} bytes")
                chunks.append(chunk)
            ctype = str(resp.getheader("Content-Type") or "")
            return clean_url, b"".join(chunks), ctype
        except (SSRFBlockedError, FetchError):
            raise
        except (OSError, ValueError, http.client.HTTPException, ssl.SSLError) as exc:
            if expired.is_set() or isinstance(exc, (TimeoutError, socket.timeout)) or time.monotonic() >= deadline:
                raise FetchError("request deadline exceeded") from None
            raise FetchError(f"fetch failed for {host}: {type(exc).__name__}") from None
        finally:
            watchdog.cancel()
            if resp is not None and hasattr(resp, "close"):
                try:
                    resp.close()
                except Exception:
                    pass
            try:
                conn.close()
            except Exception:
                pass

    raise FetchError(f"exceeded {max_redirects} redirects")


# ---- Clean HTML-to-Markdown extractor ----

_IMAGE_TRACKER = re.compile(
    r"pixel|beacon|track|(?:^|\.)open\.|/o\.gif|/e/|list-manage\.com|mailchi\.mp|sendgrid\.net",
    re.IGNORECASE,
)
_IMAGE_CHROME = re.compile(r"avatar|logo|icon|emoji|\bauthor\b", re.IGNORECASE)


def _image_source(srcset: str) -> tuple[str, int]:
    choices = []
    for candidate in srcset.split(","):
        fields = candidate.split()
        if len(fields) != 2 or not re.fullmatch(r"(?:[1-9][0-9]{0,3}w|[12]x)", fields[1]):
            continue
        descriptor = fields[1]
        number = int(descriptor[:-1])
        if number <= 1600:
            choices.append((number, fields[0], number if descriptor.endswith("x") else 1))
    if not choices or srcset.lstrip().lower().startswith("data:"):
        return "", 1
    _, url, density = max(choices)
    return url, density


def _image_url(raw: str) -> Optional[str]:
    url = balance_deck.sanitize_feed_url(raw)
    if not url:
        return None
    parts = urlsplit(url)
    path = unquote(parts.path)
    if path.lower().endswith((".svg", ".svgz")) or _IMAGE_TRACKER.search(parts.netloc + path):
        return None
    return url


def _image_candidate(attrs: dict, picture: list, base_url: str) -> Optional[dict]:
    for key in ("width", "height"):
        dimension = (attrs.get(key) or "").strip()
        if re.fullmatch(r"[0-9]{1,8}(?:px)?", dimension) and int(dimension.removesuffix("px")) < 48:
            return None
    alt = _WS_RE.sub(" ", balance_deck.FEED_BODY_CONTROL_RE.sub("", attrs.get("alt") or "")).strip()[:200]
    if _IMAGE_CHROME.search(f"{attrs.get('class') or ''} {alt}"):
        return None
    sources = picture + [attrs]
    for source in sources:
        if (source.get("type") or "").lower() in {"image/svg+xml", "image/avif", "image/heif"}:
            continue
        src, density = _image_source(source.get("srcset") or "")
        src = src or (source.get("src") or "").strip()
        if not src:
            continue
        try:
            url = _image_url(urljoin(base_url, src))
        except ValueError:
            continue
        if url:
            return {"url": url, "alt": alt, "caption": "", "density": density}
    return None


class _HTMLToMarkdownParser(html.parser.HTMLParser):
    _SKIP_TAGS = frozenset({
        "script", "style", "nav", "header", "footer", "aside",
        "form", "noscript", "svg", "iframe", "template", "button", "input", "select", "textarea",
    })
    _BLOCK_BREAK = frozenset({"p", "div", "section", "article", "main", "br", "hr", "tr"})

    def __init__(self, *, base_url: str = "", target_container: Optional[str] = None, capture_images: bool = False) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.target_container = target_container
        self._in_target = target_container is None
        self._target_depth = 0
        self._skip_depth = 0
        self._in_pre = False
        self._in_code = False
        self._fence = "```"
        self._quote_depth = 0
        self._list_stack: List[List[Any]] = []
        self._line_start = True
        self._li_start = False
        self._inline_stack: List[Tuple[str, Optional[str], List[str]]] = []
        self._parts: List[str] = []
        self.capture_images = capture_images
        self.images: list[dict] = []
        self._figures: list[tuple[list[dict], list[str]]] = []
        self._caption: Optional[list[str]] = None
        self._picture: Optional[list[dict]] = None

    def _emit(self, text: str) -> None:
        if self._inline_stack:
            self._inline_stack[-1][2].append(text)
        else:
            for part in re.split(r"(\n)", text):
                if not part:
                    continue
                if self._line_start and self._quote_depth:
                    self._parts.append(("> " * self._quote_depth).rstrip() + (" " if part != "\n" else ""))
                self._parts.append(part)
                self._line_start = part == "\n"

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        if self.target_container and t == self.target_container and not self._skip_depth:
            self._in_target = True
            self._target_depth += 1
            return
        if not self._in_target:
            return
        if t in self._SKIP_TAGS:
            if t not in {"input"}:
                self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if self._caption is not None:
            if t in self._BLOCK_BREAK:
                self._caption.append(" ")
            return
        if self.capture_images and not self._in_pre and not self._in_code:
            if t == "figure":
                self._figures.append(([], []))
            elif t == "figcaption" and self._figures:
                self._caption = self._figures[-1][1]
                return
            elif t == "picture":
                self._picture = []
            elif t == "source" and self._picture is not None:
                if len(self._picture) < MAX_PICTURE_SOURCES:
                    self._picture.append(dict(attrs))
            elif t == "img":
                # A picture's sources belong to its first image only.
                picture, self._picture = self._picture or [], None
                image = _image_candidate(dict(attrs), picture, self.base_url)
                if image:
                    alt = image["alt"].replace("[", "").replace("]", "")
                    # A linked image is a figure, with its own Lightbox trigger.
                    stack, self._inline_stack = self._inline_stack, []
                    self._emit(f"\n\n![{alt}](rimg:{len(self.images)})\n\n")
                    self._inline_stack = stack
                    self.images.append(image)
                    if self._figures:
                        self._figures[-1][0].append(image)
                return
        if t in ("h1", "h2", "h3", "h4"):
            self._emit("\n\n" + "#" * int(t[1]) + " ")
        elif t in {"p", "div", "section", "figure", "figcaption"}:
            if not (t == "p" and self._li_start):
                self._emit("\n\n")
        elif t == "br":
            self._emit("  \n")
        elif t == "hr":
            self._emit("\n\n---\n\n")
        elif t == "blockquote":
            self._emit("\n\n")
            self._quote_depth += 1
        elif t in ("ul", "ol"):
            try:
                start = int(dict(attrs).get("start") or 1)
            except ValueError:
                start = 1
            self._list_stack.append([t, start])
            self._emit("\n")
        elif t == "li":
            prefix = "- "
            if self._list_stack and self._list_stack[-1][0] == "ol":
                try:
                    self._list_stack[-1][1] = int(dict(attrs).get("value") or self._list_stack[-1][1])
                except ValueError:
                    pass
                prefix = f"{self._list_stack[-1][1]}. "
                self._list_stack[-1][1] += 1
            self._emit("\n" + "  " * max(0, len(self._list_stack) - 1) + prefix)
            self._li_start = True
        elif t == "pre":
            self._in_pre = True
            self._emit("\n\n" + self._fence + "\n")
        elif t == "code":
            if not self._in_pre:
                self._in_code = True
                self._inline_stack.append((t, "`", []))
        elif t in ("strong", "b", "em", "i"):
            self._inline_stack.append((t, "**" if t in ("strong", "b") else "*", []))
        elif t == "a":
            href = ""
            for k, v in attrs:
                if k.lower() == "href" and v:
                    href = v.strip()
                    break
            if not href or href.startswith("#"):
                safe = None
            else:
                resolved = urljoin(self.base_url, href) if self.base_url else href
                safe = balance_deck.sanitize_feed_url(resolved)
            self._inline_stack.append((t, safe, []))

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if self.target_container and t == self.target_container and self._target_depth > 0 and not self._skip_depth:
            self._target_depth -= 1
            if self._target_depth == 0:
                self._in_target = False
            return
        if not self._in_target:
            return
        if t in self._SKIP_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if self._skip_depth > 0:
            return
        if self._caption is not None:
            if t != "figcaption":
                return
            self._caption = None
        if t == "picture":
            self._picture = None
        if t == "figure" and self._figures:
            images, words = self._figures.pop()
            caption = _WS_RE.sub(" ", balance_deck.FEED_BODY_CONTROL_RE.sub("", "".join(words))).strip()[:300]
            for image in images:
                image["caption"] = caption
        if t in {"h1", "h2", "h3", "h4", "p", "div", "section", "figure", "figcaption"}:
            self._emit("\n\n")
        elif t == "blockquote":
            self._emit("\n\n")
            self._quote_depth = max(0, self._quote_depth - 1)
        elif t == "li":
            self._li_start = False
        elif t in ("ul", "ol"):
            if self._list_stack:
                self._list_stack.pop()
            self._emit("\n\n")
        elif t == "pre":
            self._in_pre = False
            self._emit(("" if self._line_start else "\n") + self._fence + "\n\n")
        elif self._inline_stack and self._inline_stack[-1][0] == t:
            self._finish_inline()

    def _finish_inline(self) -> None:
        t, marker, buf = self._inline_stack.pop()
        text = "".join(buf)
        leading = text[:len(text) - len(text.lstrip())]
        trailing = text[len(text.rstrip()):]
        content = text.strip()
        if t == "code":
            self._in_code = False
            marker = "`" * (1 + max((len(m[0]) for m in re.finditer(r"`+", content)), default=0))
        if content:
            if t == "a":
                content = _WS_RE.sub(" ", content)
                self._emit(f"[{content}]({marker})" if marker else content)
            else:
                self._emit(f"{leading}{marker}{content}{marker}{trailing}")
        elif text:
            self._emit(" ")

    def handle_data(self, data: str) -> None:
        if not self._in_target or self._skip_depth > 0 or not data:
            return
        if self._caption is not None:
            self._caption.append(data)
            return
        if self._in_pre:
            self._emit(data)
            return
        cleaned = _WS_RE.sub(" ", data)
        if cleaned.strip() or self._inline_stack or not self._line_start:
            self._emit(cleaned)
        if cleaned.strip():
            self._li_start = False

    def markdown(self) -> str:
        while self._inline_stack:
            self._finish_inline()
        raw = "".join(self._parts)
        raw = balance_deck.FEED_BODY_CONTROL_RE.sub("", raw)
        lines: List[str] = []
        in_code = False
        for line in raw.splitlines():
            stripped = line.strip()
            content = re.sub(r"^(?:> ?)+", "", stripped)
            if content == self._fence:
                in_code = not in_code
                lines.append(line.rstrip())
            elif in_code:
                lines.append(line)
            elif not stripped:
                if lines and lines[-1]:
                    lines.append("")
            elif re.fullmatch(r"[> ]+", stripped):
                if lines and lines[-1] and not re.fullmatch(r"[> ]+", lines[-1]):
                    lines.append(stripped)
            elif stripped not in {"**", "*", "****", "#", "##", "###", "####", "-"}:
                lines.append(line if line.endswith("  ") else line.rstrip())
        while lines and (not lines[-1] or re.fullmatch(r"[> ]+", lines[-1])):
            lines.pop()
        out = "\n".join(lines).strip()
        return out[: balance_deck.FEED_ITEM_BODY_MAX]


def html_to_markdown(
    html_text: str, *, base_url: str = "", prefer_article: bool = False, images: Optional[list[dict]] = None,
) -> str:
    """Convert HTML into safe Markdown and optionally collect its article figures."""
    if not isinstance(html_text, str) or not html_text.strip():
        return ""
    lower = html_text.lower()
    containers = [tag for tag in ("article", "main", "body") if f"<{tag}" in lower] if prefer_article else []
    fence = "`" * max(3, max((len(m[0]) + 1 for m in re.finditer(r"`+", html_text)), default=3))
    for container in [*containers, None]:
        parser = _HTMLToMarkdownParser(base_url=base_url, target_container=container, capture_images=images is not None)
        parser._fence = fence
        parser.feed(html_text)
        parser.close()
        md = parser.markdown()
        if container in ("body", None) or len(_markdown_to_plain(md)) >= 200:
            if images is not None:
                images.extend(parser.images)
            return md
    return ""


def strip_leading_title_echo(md: str, title: str) -> str:
    """Drop only a standalone first line whose formatted label exactly repeats the title."""
    first, _, rest = md.partition("\n")
    label = first.strip()
    if len(label) > balance_deck.FEED_ITEM_TITLE_MAX + balance_deck.FEED_ITEM_URL_MAX + 16:
        return md
    if rest and not rest.startswith("\n") and not re.match(r"^#{1,6} ", label):
        return md
    wanted = _WS_RE.sub(" ", title).strip()
    for _ in range(16):
        if _WS_RE.sub(" ", label) == wanted:
            return rest.lstrip("\n")
        unwrapped = re.sub(r"^#{1,6} +", "", label)
        if unwrapped == label:
            m = re.fullmatch(r"(\*{1,3})(.+)\1", label)
            link = re.fullmatch(r"\[(.+)\]\(\S+\)", label)
            if m:
                unwrapped = m[2]
            elif link:
                unwrapped = link[1]
            else:
                return md
        label = unwrapped.strip()
    return md


_PROMO_RE = re.compile(
    r"\b(?:subscrib(?:e|ing)|sign up|newsletter forwarded|paid subscriber|holiday sale|percent off|"
    r"all access|upgrade to|follow us on|delivery settings|uncheck the box|hit reply|"
    r"that['’]s all for this week)\b", re.I,
)
_CREDIT_RE = re.compile(
    r"\billustration\.?$|^\(?Photo(?:graph)? by\b|Getty Images|^Image(?: credit)?:|"
    r"^Courtesy of\b|^Source: Unsplash\b|/Every illustration", re.I,
)
_HEADING_RE = re.compile(r"^#{1,6}[ \t]")
_LINK_BYLINE_RE = re.compile(
    r"by \[([^\[\]\n]+)\]\([^()\n]+\)\s*in \[[^\[\]\n]+\]\([^()\n]+\)", re.I,
)
_NAME_BYLINE_RE = re.compile(r"By ([A-Z][\w.'’\-]*(?: (?:[A-Z][\w.'’\-]*|de|van|von|and))*)")
_TRAILING_LINK_RE = re.compile(
    r"(?:\[(?:Subscribe|Comments)\]|The \[comments section is here\])\(", re.I,
)
_TITLE_TAG_RE = re.compile(r"^\[([A-Z][A-Z0-9 -]{0,30})\] +")


def _fenced_runs(md: str):
    """Yield alternating prose and fenced code runs, keeping fence widths intact."""
    lines: List[str] = []
    width = 0
    for line in md.split("\n"):
        stripped = line.lstrip(" >")
        if stripped.startswith("```"):
            marker = len(stripped) - len(stripped.lstrip("`"))
            if not width:
                if lines:
                    yield False, lines
                lines = []
                width = marker
            elif marker >= width and not stripped[marker:].strip():
                lines.append(line)
                yield True, lines
                lines = []
                width = 0
                continue
        lines.append(line)
    if lines:
        yield bool(width), lines


def _leading_byline(line: str) -> str:
    if len(line) >= 120:
        return ""
    match = _LINK_BYLINE_RE.fullmatch(line) or _NAME_BYLINE_RE.fullmatch(line)
    return match[1] if match else ""


def _section_kicker(text: str) -> bool:
    return 0 < len(text) < 24 and text[0] not in "#>[-*`" and text[-1].isalnum()


def clean_article_md(md: str, title: str, source: str) -> str:
    """Strip feed boilerplate from prose blocks and leave fenced code untouched."""
    runs = list(_fenced_runs(strip_leading_title_echo(md, title)))
    if runs and not runs[0][0]:
        lines = runs[0][1]
        if lines and (len(lines) == 1 or not lines[1].strip() or _HEADING_RE.match(lines[1])) and _leading_byline(lines[0].strip()):
            lines.pop(0)
    if runs and not runs[-1][0]:
        lines = runs[-1][1]
        for i in range(len(lines) - 1, -1, -1):
            if lines[i].strip() == "---":
                tail = "\n".join(lines[i + 1:]).strip()
                if 0 < len(tail) < 900 and _PROMO_RE.search(tail):
                    del lines[i:]
                break

    cleaned: List[str] = []
    for is_code, lines in runs:
        if is_code:
            cleaned.extend(lines)
            cleaned.append("")
            continue
        prose = "\n".join(lines)
        prose = re.sub(r"\*{4,}", "***", prose)
        prose = re.sub(r"\)(in|by) \[", r") \1 [", prose)
        for paragraph in re.split(r"\n(?:[ \t]*\n)+", prose.strip("\n")):
            plain = paragraph.strip()
            promo = _PROMO_RE.search(plain) and len(_markdown_to_plain(plain)) < 400
            if promo or (
                0 < len(plain) < 140 and "\n" not in plain and _CREDIT_RE.search(plain)
            ):
                continue
            block = paragraph.split("\n")
            for i, line in enumerate(block):
                text = line.strip()
                if _section_kicker(text) and i + 1 < len(block) and _HEADING_RE.match(block[i + 1]):
                    continue
                if _HEADING_RE.match(text) and cleaned and cleaned[-1] == "" and len(cleaned) > 1:
                    prior = cleaned[-2].strip()
                    if _section_kicker(prior) and (len(cleaned) == 2 or not cleaned[-3].strip()):
                        del cleaned[-2:]
                cleaned.append(line)
            cleaned.append("")

    while cleaned and not cleaned[-1].strip():
        cleaned.pop()
    while cleaned and not (runs and runs[-1][0]):
        trailing = cleaned[-1].strip()
        match = _TRAILING_LINK_RE.match(trailing)
        if not match or len(trailing) > balance_deck.FEED_ITEM_URL_MAX + 32:
            break
        text, labels = _replace_markdown_links(trailing)
        if len(labels) != 1 or text != trailing[:trailing.index("[")] + labels[0]:
            break
        cleaned.pop()
        while cleaned and not cleaned[-1].strip():
            cleaned.pop()
    return "\n".join(cleaned).strip()


def _display_title(title: str, tags: List[str]) -> Tuple[str, List[str]]:
    title_tags = []
    while match := _TITLE_TAG_RE.match(title):
        if not title[match.end():]:
            break
        title_tags.append(match[1])
        title = title[match.end():]
    return title, list(dict.fromkeys(title_tags + tags))


def _clean_entry(md: str, original_title: str, title: str, source: str) -> Tuple[str, str]:
    md = strip_leading_title_echo(md, original_title)
    md = strip_leading_title_echo(md, title)
    return clean_article_md(md, title, source), _leading_byline(md.partition("\n")[0].strip())


def _replace_markdown_links(text: str) -> Tuple[str, List[str]]:
    # Index delimiter pairs once so malformed links cannot repeatedly scan the same suffix.
    brackets: Dict[int, int] = {}
    parens: Dict[int, int] = {}
    square: List[int] = []
    round_: List[int] = []
    for i, ch in enumerate(text):
        if ch == "[":
            square.append(i)
        elif ch == "]" and square:
            brackets[square.pop()] = i
        elif ch == "(":
            round_.append(i)
        elif ch == ")" and round_:
            parens[round_.pop()] = i
        elif ch.isspace():
            round_.clear()
            if ch == "\n":
                square.clear()
    out: List[str] = []
    labels: List[str] = []
    i = 0
    while i < len(text):
        bracket = brackets.get(i, -2)
        end = parens.get(bracket + 1, -1)
        if bracket > i + 1 and end > bracket + 2:
            label = text[i + 1:bracket]
            labels.append(label)
            out.append(label)
            i = end + 1
        else:
            out.append(text[i])
            i += 1
    return "".join(out), labels


def _plain_text(text: str) -> str:
    text = re.sub(r"^[#>\-*•\d. \t]+", "", text, flags=re.MULTILINE)
    return _WS_RE.sub(" ", text.replace("*", "").replace("`", "")).strip()


def _article_text(md: str) -> Tuple[str, int]:
    text, labels = _replace_markdown_links("\n".join(
        "\n".join(line for line in lines if not reading_images.IMAGE_TOKEN.fullmatch(line))
        for is_code, lines in _fenced_runs(md) if not is_code
    ))
    return _plain_text(text), sum(len(_plain_text(label)) for label in labels)


def _markdown_to_plain(md: str) -> str:
    return _article_text(md)[0]


def _eligible_article(md: str, min_words: int) -> bool:
    plain, link_chars = _article_text(md)
    return len(plain.split()) >= min_words and link_chars <= 0.45 * len(plain)


def build_teaser(md: str, *, fallback: str = "", max_chars: int = 300) -> str:
    """Build a crisp 1-2 sentence plain-text teaser (<= 300 chars)."""
    plain = _markdown_to_plain(md) or _markdown_to_plain(fallback)
    if not plain:
        return ""
    sents = [s.strip() for s in _SENTENCE_SPLIT_RE.split(plain) if s.strip()]
    picked: List[str] = []
    for sent in sents[:2]:
        cand = " ".join(picked + [sent]) if picked else sent
        if len(cand) <= max_chars:
            picked.append(sent)
        else:
            break
    out = " ".join(picked) if picked else plain[:max_chars]
    if len(out) > max_chars:
        cut = out[: max_chars - 1].rsplit(" ", 1)[0].rstrip(" ,;:")
        out = f"{cut}…"
    return out[: balance_deck.FEED_ITEM_TEASER_MAX]


def compute_read_min(md: str) -> int:
    words = len(_markdown_to_plain(md).split())
    return max(1, min(60, round(words / 220)))


def make_item_id(source_key: str, url: str) -> str:
    slug = _clean_slug(source_key)
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:10]
    return f"{slug}-{digest}"


# ---- RSS 2.0 + Atom 1.0 feed parser ----

def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()


def _parse_timestamp(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    try:
        iso_cand = s[:-1] + "+00:00" if s.endswith("Z") else s
        d = dt.datetime.fromisoformat(iso_cand)
        if d.tzinfo is None:
            d = d.replace(tzinfo=dt.timezone.utc)
        return d.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        pass
    try:
        d = email.utils.parsedate_to_datetime(s)
        if d is not None:
            if d.tzinfo is None:
                d = d.replace(tzinfo=dt.timezone.utc)
            return d.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        pass
    return ""


def parse_feed_xml(xml_bytes: bytes, *, source_key: str, source_label: str = "", base_url: str = "") -> List[Dict[str, Any]]:
    """Parse RSS 2.0 or Atom 1.0 XML bytes into raw normalized feed entry dicts."""
    if not xml_bytes or not xml_bytes.strip():
        return []
    try:
        text = xml_bytes.decode("utf-8", errors="replace")
    except Exception:
        return []
    if _XML_UNSAFE_DECL_RE.search(text):
        raise FetchError("rejected XML containing DOCTYPE or ENTITY declaration")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise FetchError(f"malformed feed XML: {exc}") from None

    root_name = _local_name(root.tag)
    entries: List[Dict[str, Any]] = []
    feed_title = ""

    if root_name == "feed":
        # Atom 1.0
        for child in root:
            if _local_name(child.tag) == "title" and (child.text or "").strip():
                feed_title = html.unescape(child.text.strip())
                break
        for child in root:
            if _local_name(child.tag) != "entry":
                continue
            title = ""
            link = ""
            published = ""
            author = ""
            content_html = ""
            summary_html = ""
            for el in child:
                ln = _local_name(el.tag)
                txt = (el.text or "").strip()
                if ln == "title" and txt:
                    title = _WS_RE.sub(" ", html.unescape(txt))[: balance_deck.FEED_ITEM_TITLE_MAX]
                elif ln == "link":
                    href = (el.attrib.get("href") or txt).strip()
                    rel = (el.attrib.get("rel") or "alternate").strip().lower()
                    if href and (rel == "alternate" or not link):
                        link = urljoin(base_url, href) if base_url else href
                elif ln in ("published", "updated") and txt:
                    ts = _parse_timestamp(txt)
                    if ts and (ln == "published" or not published):
                        published = ts
                elif ln == "author":
                    author = next(((node.text or "") for node in el if _local_name(node.tag) == "name"), "")
                elif ln == "content" and txt:
                    content_html = txt
                elif ln == "summary" and txt:
                    summary_html = txt
            clean_url = balance_deck.sanitize_feed_url(link)
            if not title or not clean_url:
                continue
            raw_html = content_html if len(content_html) >= len(summary_html) else summary_html
            entries.append({
                "source_key": source_key,
                "source": publication_name(source_key, source_label, feed_title),
                "author": author,
                "title": title,
                "url": clean_url,
                "published_at": published,
                "raw_html": raw_html,
            })
    else:
        # RSS 2.0 / RSS 1.0
        channel = next((c for c in root if _local_name(c.tag) == "channel"), root)
        for child in channel:
            if _local_name(child.tag) == "title" and (child.text or "").strip():
                feed_title = html.unescape(child.text.strip())
                break
        item_nodes = [c for c in channel if _local_name(c.tag) == "item"]
        if not item_nodes:
            item_nodes = [c for c in root if _local_name(c.tag) == "item"]
        for item in item_nodes:
            title = ""
            link = ""
            published = ""
            author = ""
            encoded_html = ""
            desc_html = ""
            for el in item:
                ln = _local_name(el.tag)
                txt = (el.text or "").strip()
                if ln == "title" and txt:
                    title = _WS_RE.sub(" ", html.unescape(txt))[: balance_deck.FEED_ITEM_TITLE_MAX]
                elif ln == "link" and txt and not link:
                    link = urljoin(base_url, txt) if base_url else txt
                elif ln in ("pubdate", "date", "published", "updated") and txt and not published:
                    published = _parse_timestamp(txt)
                elif ln == "creator" or (ln == "author" and "@" not in txt):
                    author = txt
                elif ln == "encoded" and txt:
                    encoded_html = txt
                elif ln == "description" and txt:
                    desc_html = txt
            clean_url = balance_deck.sanitize_feed_url(link)
            if not title or not clean_url:
                continue
            raw_html = encoded_html if len(encoded_html) >= len(desc_html) else desc_html
            entries.append({
                "source_key": source_key,
                "source": publication_name(source_key, source_label, feed_title),
                "author": author,
                "title": title,
                "url": clean_url,
                "published_at": published,
                "raw_html": raw_html,
            })

    return entries


# ---- Votes, scoring, Jev hook, atomic write, and preflight ----

def _read_feed_feedback(db_path: Path) -> Dict[str, Dict[str, Any]]:
    if not db_path.is_file() or db_path.is_symlink():
        return {}
    try:
        conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2.0)
        try:
            return balance_deck.feed_vote_summary(conn)
        finally:
            conn.close()
    except sqlite3.Error:
        return {}


def load_feed_votes(db_path: Path) -> Tuple[Set[str], Set[str], Set[str]]:
    """Read downvoted, upvoted and seen IDs from the local database."""
    votes = _read_feed_feedback(db_path)
    return (
        {iid for iid, row in votes.items() if row["vote"] == "down"},
        {iid for iid, row in votes.items() if row["vote"] == "up"},
        set(votes),
    )


def _domain_of(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def score_and_select_items(
    candidates: List[Dict[str, Any]],
    *,
    taste: Dict[str, List[str]],
    downvoted_ids: Set[str],
    quality_ids: Optional[Set[str]] = None,
    seen_ids: Set[str],
    existing_items: List[Dict[str, Any]],
    now: dt.datetime,
    max_per_source: int = DEFAULT_MAX_PER_SOURCE,
    max_active: int = DEFAULT_MAX_ACTIVE_ITEMS,
    max_total: int = DEFAULT_MAX_TOTAL_ITEMS,
    seen_retention_hours: float = DEFAULT_SEEN_RETENTION_HOURS,
    pending_images: bool = False,
) -> List[Dict[str, Any]]:
    """Filter downvotes/mutes, score locally by taste + freshness, enforce source diversity, and preserve recent seen items."""
    skips = [s.lower() for s in taste.get("skips", []) if s]
    interests = [w.lower() for w in taste.get("interests", []) if w]

    # Track domains of previously downvoted items for gentle demotion
    down_domains: Set[str] = {
        _domain_of(it.get("url", "")) for it in existing_items if it.get("id") in downvoted_ids and it["id"] not in (quality_ids or ())
    }
    down_domains.discard("")

    filtered: List[Dict[str, Any]] = []
    seen_item_ids: Set[str] = set()
    for cand in candidates:
        cid = cand["id"]
        if cid in seen_item_ids or cid in downvoted_ids:
            continue
        haystack = f"{cand.get('title', '')} {cand.get('teaser', '')}".lower()
        if any(phrase in haystack for phrase in skips):
            continue
        seen_item_ids.add(cid)
        filtered.append(cand)

    def _calc_score(item: Dict[str, Any]) -> float:
        s = 3.0 if item.get("_bucket") == "pinned" else 1.0
        ts = item.get("published_at") or ""
        if ts:
            try:
                pub = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
                age_h = max(0.0, (now - pub).total_seconds() / 3600.0)
                s += max(0.0, 4.0 - (age_h / 24.0))
            except ValueError:
                pass
        hay = f"{item.get('title', '')} {item.get('teaser', '')}".lower()
        hits = sum(1 for kw in interests if kw in hay)
        s += min(4.0, hits * 0.8)
        if len(item.get("body_md", "")) >= DEFAULT_MIN_FULLTEXT_CHARS:
            s += 0.5
        if _domain_of(item.get("url", "")) in down_domains:
            s -= 2.0
        return s

    unseen_cands = [it for it in filtered if it["id"] not in seen_ids]
    unseen_cands.sort(key=lambda it: (_calc_score(it), it.get("published_at", "")), reverse=True)

    buckets: Dict[str, List[Dict[str, Any]]] = {}
    for item in unseen_cands:
        key = item.get("_source_key") or item.get("source") or "feed"
        if len(buckets.get(key, [])) < max_per_source:
            buckets.setdefault(key, []).append(item)
    selected: List[Dict[str, Any]] = []
    selected_ids: Set[str] = set()
    last_source = None
    while buckets and len(selected) < max_active:
        keys = list(buckets)
        if len(keys) > 1 and keys[0] == last_source:
            keys = keys[1:] + keys[:1]
        for key in keys:
            if len(selected) >= max_active:
                break
            item = buckets[key].pop(0)
            selected.append(_strip_internal(item))
            selected_ids.add(item["id"])
            last_source = key
            if not buckets[key]:
                del buckets[key]

    # Preserve recently seen non-downvoted items (up to 48h) up to max_total
    cutoff = now - dt.timedelta(hours=seen_retention_hours)
    for prev in existing_items:
        if len(selected) >= max_total:
            break
        pid = prev.get("id")
        if not pid or pid in selected_ids or pid in downvoted_ids:
            continue
        if pid in seen_ids:
            pub_raw = prev.get("published_at") or ""
            if pub_raw:
                try:
                    pub_dt = dt.datetime.fromisoformat(pub_raw.replace("Z", "+00:00"))
                    if pub_dt < cutoff:
                        continue
                except ValueError:
                    pass
            selected.append(_strip_internal(prev))
            selected_ids.add(pid)

    return balance_deck.parse_feed_items(selected, pending_images=pending_images)


def _strip_internal(item: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": item["id"],
        "kind": item.get("kind", "news"),
        "title": item["title"],
        "source": item.get("source", ""),
        "author": item.get("author", ""),
        "tier": item.get("tier", ""),
        "via": item.get("via", ""),
        "url": item["url"],
        "teaser": item.get("teaser", ""),
        "body_md": item.get("body_md", ""),
        "published_at": item.get("published_at", ""),
        "read_min": int(item.get("read_min") or 3),
        "tags": list(item.get("tags") or []),
        "images": item.get("images", []),
    }


def write_feed_items_atomic(state_dir: Path, items: List[Dict[str, Any]], *, now: dt.datetime) -> Path:
    """Validate through balance_deck.parse_feed_items and atomically write 0600 feed_items.json."""
    state_dir = Path(state_dir)
    if state_dir.is_symlink():
        raise ConfigError("state_dir must not be a symlink")
    state_dir.mkdir(parents=True, exist_ok=True)
    out_path = state_dir / "feed_items.json"
    if out_path.is_symlink():
        raise ConfigError("feed_items.json must not be a symlink")
    clean_items = balance_deck.parse_feed_items(items)
    payload = {
        "schema": "feed-items.v1",
        "updated_at": now.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "items": clean_items,
    }
    raw = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=".feed_items.", suffix=".tmp", dir=str(state_dir))
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, raw)
        os.fsync(fd)
        os.close(fd)
        fd = -1
        os.replace(tmp_name, out_path)
    except Exception:
        if fd >= 0:
            os.close(fd)
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return out_path


def preflight_status(
    state_dir: Path,
    *,
    min_unseen: int = DEFAULT_MIN_UNSEEN,
    min_words: int = DEFAULT_MIN_WORDS,
    max_age_hours: float = DEFAULT_MAX_AGE_HOURS,
    now: Optional[dt.datetime] = None,
) -> Tuple[int, Dict[str, Any]]:
    """0-token preflight: returns (10, summary) when stash is fresh and healthy, else (0, summary)."""
    now_dt = now or dt.datetime.now(dt.timezone.utc)
    state_dir = Path(state_dir)
    feed_path = state_dir / "feed_items.json"
    db_path = state_dir / "desk.db"

    raw = balance_deck.read_private_json(feed_path, balance_deck.FEED_ITEMS_MAX_BYTES)
    items = balance_deck.parse_feed_items(raw) if raw is not None else []
    votes = _read_feed_feedback(db_path)
    mutes = {row["mute_key"] for row in votes.values()} - {""}
    unseen = [
        it for it in items if it["id"] not in votes and balance_deck.feed_mute_key(it) not in mutes
        and _eligible_article(clean_article_md(it["body_md"], it["title"], it["source"]), min_words)
    ]

    age_hours: Optional[float] = None
    if isinstance(raw, dict) and isinstance(raw.get("updated_at"), str):
        ts = _parse_timestamp(raw["updated_at"])
        if ts:
            upd = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
            age_hours = round(max(0.0, (now_dt - upd).total_seconds() / 3600.0), 2)
    if age_hours is None and feed_path.is_file() and not feed_path.is_symlink():
        try:
            mtime = feed_path.stat().st_mtime
            age_hours = round(max(0.0, (now_dt.timestamp() - mtime) / 3600.0), 2)
        except OSError:
            age_hours = None

    quiet = len(unseen) >= min_unseen and age_hours is not None and age_hours < max_age_hours
    summary = {
        "unseen_count": len(unseen),
        "total_count": len(items),
        "age_hours": age_hours,
        "min_unseen": min_unseen,
        "min_words": min_words,
        "max_age_hours": max_age_hours,
        "needs_refresh": not quiet,
    }
    return (10 if quiet else 0), summary


class _ImagePass:
    def __init__(self, state_dir: Path, fetcher: Callable[..., Tuple[str, bytes, str]]) -> None:
        self.state_dir = state_dir
        self.fetcher = fetcher
        self.requests = self.downloaded = self.saved = 0
        self._by_url: dict[str, Optional[dict]] = {}
        self.deadline = time.monotonic() + MAX_IMAGE_REQUESTS * IMAGE_TIMEOUT

    def _count_bytes(self, size: int) -> None:
        self.downloaded += size

    def _charge_request(self) -> None:
        if self.requests >= MAX_IMAGE_REQUESTS:
            raise FetchError("image request budget exhausted")
        self.requests += 1

    def _fetch_image(self, url: str) -> Optional[dict]:
        if url in self._by_url:
            return self._by_url[url]
        timeout = min(IMAGE_TIMEOUT, self.deadline - time.monotonic())
        # Reserve one byte to detect a body that overruns its limit.
        limit = min(reading_images.MAX_BYTES, MAX_IMAGE_RUN_BYTES - self.downloaded - 1)
        if self.requests >= MAX_IMAGE_REQUESTS or limit < 1 or timeout <= 0.05:
            return None
        image = None
        # One figure's failure, whatever its cause, skips that figure and never the refresh.
        try:
            if self.fetcher is fetch_url:
                options = {"on_bytes": self._count_bytes, "image_request": True, "on_request": self._charge_request}
            else:
                options = {}
                self._charge_request()
            _, blob, _ = self.fetcher(url, max_bytes=limit, timeout=timeout, **options)
            if not options:
                self._count_bytes(len(blob))
            if len(blob) <= limit:
                image = reading_images.save_image(self.state_dir, blob)
        except (FetchError, PhotoStoreError, OSError, ValueError, http.client.HTTPException):
            pass
        self._by_url[url] = image
        return image

    def embed(self, item: dict, candidates: list[dict]) -> None:
        images = []
        seen_ids = set()
        lines = []
        for is_code, block in _fenced_runs(item["body_md"]):
            if is_code:
                lines.extend(block)
                continue
            for line in block:
                token = reading_images.IMAGE_TOKEN.fullmatch(line)
                if not token:
                    lines.append(line)
                    continue
                index = token[2]
                if len(images) >= reading_images.MAX_FIGURES or len(index) > 8 or int(index) >= len(candidates):
                    continue
                candidate = candidates[int(index)]
                stored = self._fetch_image(candidate["url"])
                if not stored or stored["id"] in seen_ids:
                    continue
                seen_ids.add(stored["id"])
                image = dict(stored, alt=candidate["alt"], caption=candidate["caption"])
                if candidate["density"] == 2:
                    image["density"] = 2
                images.append(image)
                alt = image["alt"].replace("[", "").replace("]", "")
                lines.append(f"{token[1]}![{alt}](rimg:{image['id']})")
        self.saved += len(images)
        item["images"] = images
        item["body_md"] = "\n".join(lines)


def run_fetch(
    *,
    config_dir: Path = DEFAULT_CONFIG_DIR,
    state_dir: Path = DEFAULT_STATE_DIR,
    fetch_articles: bool = True,
    max_article_fetches: int = DEFAULT_MAX_ARTICLE_FETCHES,
    min_words: int = DEFAULT_MIN_WORDS,
    now: Optional[dt.datetime] = None,
    fetch_images: bool = False,
    fetcher: Callable[..., Tuple[str, bytes, str]] = fetch_url,
) -> Dict[str, Any]:
    """Run one bounded fetch + clean Markdown extraction + taste/vote selection cycle."""
    now_dt = now or dt.datetime.now(dt.timezone.utc)
    sources = load_sources_config(config_dir)
    taste = load_taste_profile(config_dir)
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    state_fd = _open_dir_nofollow(state_dir)
    try:
        # One refresh at a time, from its read of the stash to its figure sweep: an overlapping
        # refresh could otherwise reuse a figure the other one just collected.
        fcntl.flock(state_fd, fcntl.LOCK_EX)
        return _refresh_locked(
            sources, taste, state_dir=state_dir, fetch_articles=fetch_articles,
            max_article_fetches=max_article_fetches, min_words=min_words, now_dt=now_dt,
            fetch_images=fetch_images, fetcher=fetcher,
        )
    finally:
        os.close(state_fd)


def _refresh_locked(
    sources: List[Dict[str, Any]],
    taste: Dict[str, List[str]],
    *,
    state_dir: Path,
    fetch_articles: bool,
    max_article_fetches: int,
    min_words: int,
    now_dt: dt.datetime,
    fetch_images: bool,
    fetcher: Callable[..., Tuple[str, bytes, str]],
) -> Dict[str, Any]:
    existing = balance_deck.read_feed_items(state_dir / "feed_items.json")
    existing_by_id = {it["id"]: it for it in existing}
    votes = _read_feed_feedback(state_dir / "desk.db")
    down_ids = {iid for iid, row in votes.items() if row["vote"] == "down"}
    quality_ids = {iid for iid, row in votes.items() if row["quality_flag"]}
    mutes = {row["mute_key"] for row in votes.values()} - {""}
    seen_ids = set(votes)

    candidates: List[Dict[str, Any]] = []
    figures_by_id: dict[str, list[dict]] = {}
    article_fetches = 0
    feed_errors: List[str] = []
    skip_phrases = [s.lower() for s in taste.get("skips", []) if s]

    for src in sources:
        try:
            final_url, body, _ctype = fetcher(src["url"], max_bytes=FEED_MAX_BYTES)
            entries = parse_feed_xml(body, source_key=src["key"], source_label=src["label"], base_url=final_url)
        except (SSRFBlockedError, FetchError) as exc:
            feed_errors.append(f"{src['key']}: {exc}")
            continue

        for entry in entries[:25]:
            iid = make_item_id(src["key"], entry["url"])
            if iid in down_ids:
                continue
            title, tags = _display_title(entry["title"], src["tags"])
            source = (_domain_of(entry["url"]).removeprefix("www.")
                      if src["bucket"] == "discovery" else entry["source"])
            item = {
                "id": iid, "kind": "news", "title": title, "source": source,
                "tier": src["bucket"], "via": entry["source"][:60] if src["bucket"] == "discovery" else "",
                "url": entry["url"], "tags": tags,
                "_bucket": src["bucket"], "_source_key": src["key"],
            }
            if balance_deck.feed_mute_key(item) in mutes:
                continue
            early_hay = f"{title} {entry['raw_html']}".lower()
            if any(phrase in early_hay for phrase in skip_phrases):
                continue

            prev = existing_by_id.get(iid) or {}
            figures = []
            reuse = False
            body_md, author = _clean_entry(prev.get("body_md", ""), entry["title"], title, source)
            if _eligible_article(body_md, min_words):
                reuse = True
            else:
                raw_md = html_to_markdown(entry["raw_html"], base_url=entry["url"], images=figures if fetch_images and not prev else None)
                body_md, author = _clean_entry(raw_md, entry["title"], title, source)
            if (fetch_articles and article_fetches < max_article_fetches
                    and not (reuse and prev.get("images"))
                    and (len(_markdown_to_plain(body_md)) < DEFAULT_MIN_FULLTEXT_CHARS or not _eligible_article(body_md, min_words))):
                article_fetches += 1
                try:
                    art_url, art_bytes, _act = fetcher(entry["url"], max_bytes=ARTICLE_MAX_BYTES)
                    full_figures: list[dict] = []
                    extracted = html_to_markdown(
                        art_bytes.decode("utf-8", errors="replace"), base_url=art_url, prefer_article=True,
                        images=full_figures if fetch_images and not prev else None,
                    )
                    full, full_author = _clean_entry(extracted, entry["title"], title, source)
                    if _eligible_article(full, min_words):
                        body_md, author = full, full_author or author
                        figures, reuse = full_figures, False
                except (SSRFBlockedError, FetchError):
                    pass
            if not _eligible_article(body_md, min_words):
                continue

            figures_by_id.setdefault(iid, figures)
            item.update(
                images=prev.get("images", []) if reuse else [],
                body_md=body_md, author=entry["author"] or author or prev.get("author", ""),
                teaser=build_teaser(body_md), read_min=compute_read_min(body_md),
                published_at=entry["published_at"] or now_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
            )
            candidates.append(item)

    # Refresh metadata on seen items too, and retain only eligible cached articles.
    refreshed = {item["id"]: item for item in candidates}
    retained = []
    for prev in existing:
        if balance_deck.feed_mute_key(prev) in mutes:
            continue
        item = refreshed.get(prev["id"])
        if item is None:
            title, tags = _display_title(prev["title"], prev["tags"])
            body_md, author = _clean_entry(prev["body_md"], prev["title"], title, prev["source"])
            if not _eligible_article(body_md, min_words):
                continue
            item = {**prev, "title": title, "tags": tags, "body_md": body_md,
                    "author": prev["author"] or author, "teaser": build_teaser(body_md),
                    "read_min": compute_read_min(body_md)}
        retained.append(item)

    final_items = score_and_select_items(
        candidates,
        taste=taste,
        downvoted_ids=down_ids,
        quality_ids=quality_ids,
        seen_ids=seen_ids,
        existing_items=retained,
        now=now_dt,
        pending_images=fetch_images,
    )
    image_pass = _ImagePass(state_dir, fetcher)
    if fetch_images:
        for item in final_items:
            if figures := figures_by_id.get(item["id"]):
                image_pass.embed(item, figures)
    out_path = write_feed_items_atomic(state_dir, final_items, now=now_dt)
    reading_images.garbage_collect(state_dir, final_items)
    unseen_after = sum(1 for it in final_items if it["id"] not in seen_ids)
    return {
        "ok": True,
        "written_path": str(out_path),
        "sources_checked": len(sources),
        "candidates": len(candidates),
        "article_fetches": article_fetches,
        "image_fetches": image_pass.requests,
        "image_bytes": image_pass.downloaded,
        "images_saved": image_pass.saved,
        "items_written": len(final_items),
        "unseen_items": unseen_after,
        "feed_errors": feed_errors,
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="SSRF-safe RSS/Atom fetcher for Steer Queue-Zero Reading Mix",
        epilog=f"Set {IMAGE_FETCH_FLAG}=1 to download article images. Image fetching defaults to off.",
    )
    p.add_argument("--config-dir", type=Path, default=DEFAULT_CONFIG_DIR, help="Directory with sources.toml and optional taste.md")
    p.add_argument("--state-dir", type=Path, default=DEFAULT_STATE_DIR, help="Steer state directory containing desk.db and feed_items.json")
    p.add_argument("--preflight", action="store_true", help="0-token check: exit 10 when stash is fresh and unseen >= --min-unseen, else exit 0")
    p.add_argument("--min-words", type=int, default=DEFAULT_MIN_WORDS, help="Minimum cleaned article word count")
    p.add_argument("--min-unseen", type=int, default=DEFAULT_MIN_UNSEEN, help="Minimum unseen items for preflight quiet exit")
    p.add_argument("--max-age-hours", type=float, default=DEFAULT_MAX_AGE_HOURS, help="Max stash age in hours for preflight quiet exit")
    p.add_argument("--no-fetch-articles", action="store_true", help="Skip fetching full HTML pages for short feed summaries")
    p.add_argument("--max-article-fetches", type=int, default=DEFAULT_MAX_ARTICLE_FETCHES, help="Cap full-article HTTP fetches per run")
    p.add_argument("--json", action="store_true", help="Emit JSON output")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.preflight:
        rc, summary = preflight_status(
            args.state_dir, min_unseen=max(1, args.min_unseen),
            min_words=max(1, args.min_words), max_age_hours=max(0.1, args.max_age_hours),
        )
        print(json.dumps(summary))
        return rc
    try:
        res = run_fetch(
            config_dir=args.config_dir,
            state_dir=args.state_dir,
            fetch_articles=not args.no_fetch_articles,
            fetch_images=os.environ.get(IMAGE_FETCH_FLAG) == "1",
            max_article_fetches=max(0, args.max_article_fetches),
            min_words=max(1, args.min_words),
        )
    except ConfigError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(res))
    else:
        print(f"reading-mix: wrote {res['items_written']} items ({res['unseen_items']} unseen) from {res['sources_checked']} sources")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
