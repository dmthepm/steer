"""Pure Balance Deck catalog parser and private JSON reader for Steer."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

import desk_d
from reading_images import IMAGE_ID, IMAGE_TOKEN, MAX_FIGURES

# Balance Deck cards and operator up/down feedback on them.
BALANCE_DECK_SCHEMA = "balance-deck.v1"
BALANCE_DECK_MAX_BYTES = 512 * 1024
BALANCE_DECK_MAX_CARDS = 1000
BALANCE_CARD_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,80}")
BALANCE_PILLAR_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")
BALANCE_DECK_REV_RE = re.compile(r"[0-9a-f]{16}")
BALANCE_VOTE_REASONS = ("", "Too generic", "Wrong tone", "Not my season")
BALANCE_NOTE_MAX = 280
BALANCE_TEXT_MAX = 600
BALANCE_FIELD_MAX = 120
# Every C0/C1 control plus the Unicode line/paragraph separators; a curation note is one plain line.
BALANCE_NOTE_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


def read_private_json(path: Path, max_bytes: int) -> Optional[Any]:
    """Parse a small runtime JSON file only if it is a regular file the current user owns that nobody else can write.

    Neither the file nor its directory may be a symlink. Returns None on any failure; never raises.
    """
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    cloexec = getattr(os, "O_CLOEXEC", 0)
    try:
        dir_fd = os.open(str(path.parent), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | nofollow | cloexec)
    except OSError:
        return None
    try:
        try:
            fd = os.open(path.name, os.O_RDONLY | nofollow | getattr(os, "O_NONBLOCK", 0) | cloexec, dir_fd=dir_fd)
        except OSError:
            return None
        try:
            st = os.fstat(fd)
            if (
                not stat.S_ISREG(st.st_mode)
                or st.st_uid != os.getuid()
                or st.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
                or st.st_size > max_bytes
            ):
                return None
            chunks: List[bytes] = []
            total = 0
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    return None
                chunks.append(chunk)
            return json.loads(b"".join(chunks).decode("utf-8"))
        except (OSError, UnicodeDecodeError, ValueError, RecursionError):
            return None
        finally:
            os.close(fd)
    finally:
        os.close(dir_fd)


def _balance_text(value: Any, max_len: int, *, required: bool) -> Optional[str]:
    """Return a clean single card field, or None when it is not acceptable."""
    if value is None and not required:
        return ""
    if not isinstance(value, str):
        return None
    clean = value.strip()
    if (required and not clean) or len(clean) > max_len or desk_d.CONTROL_CHAR_RE.search(clean):
        return None
    return clean


def balance_card_id(kicker: str, text: str, author: str) -> str:
    """Stable id for a card without an explicit one: the same words always give the same id."""
    digest = hashlib.sha256("\x1f".join((kicker, text, author)).encode("utf-8")).hexdigest()
    return "n-" + digest[:12]


def parse_balance_catalog(raw: Any) -> Optional[Dict[str, Any]]:
    """Strictly validate a balance-deck.v1 catalog; any defect rejects the whole file."""
    if not isinstance(raw, dict) or set(raw) - {"schema", "pillar", "updated_at", "cards"}:
        return None
    if raw.get("schema") != BALANCE_DECK_SCHEMA:
        return None
    pillar = raw.get("pillar", "family")
    if not isinstance(pillar, str) or not BALANCE_PILLAR_RE.fullmatch(pillar):
        return None
    if "updated_at" in raw and _balance_text(raw["updated_at"], 40, required=False) is None:
        return None
    cards_in = raw.get("cards")
    if not isinstance(cards_in, list) or not 1 <= len(cards_in) <= BALANCE_DECK_MAX_CARDS:
        return None
    cards: List[Dict[str, str]] = []
    seen: set = set()
    for card in cards_in:
        if not isinstance(card, dict) or set(card) - {"id", "text", "author", "kicker"}:
            return None
        cid = card.get("id")
        if not isinstance(cid, str) or not BALANCE_CARD_ID_RE.fullmatch(cid) or cid in seen:
            return None
        text = _balance_text(card.get("text"), BALANCE_TEXT_MAX, required=True)
        author = _balance_text(card.get("author"), BALANCE_FIELD_MAX, required=False)
        kicker = _balance_text(card.get("kicker"), BALANCE_FIELD_MAX, required=False)
        if text is None or author is None or kicker is None:
            return None
        seen.add(cid)
        cards.append({"id": cid, "text": text, "author": author})
    return {"pillar": pillar, "cards": cards}


def balance_cards_from_notes(raw: Any) -> List[Dict[str, str]]:
    """Built-in deck from the runtime family notes: unusable entries are skipped, ids are content hashes."""
    if not isinstance(raw, list):
        return []
    cards: List[Dict[str, str]] = []
    seen: set = set()
    for note in raw[:BALANCE_DECK_MAX_CARDS]:
        if not isinstance(note, dict):
            continue
        text = _balance_text(note.get("text"), BALANCE_TEXT_MAX, required=True)
        author = _balance_text(note.get("author"), BALANCE_FIELD_MAX, required=False)
        kicker = _balance_text(note.get("tag"), BALANCE_FIELD_MAX, required=False)
        if text is None or author is None or kicker is None:
            continue
        cid = balance_card_id(kicker, text, author)
        if cid in seen:
            continue
        seen.add(cid)
        cards.append({"id": cid, "text": text, "author": author})
    return cards


# ---- Queue-Zero Mix & local reading stash (feed_items.json) ----

QUEUE_ZERO_MIX_KEYS = ("balance", "news", "photos")
DEFAULT_QUEUE_ZERO_MIX: Dict[str, int] = {"balance": 100, "news": 0, "photos": 0}
QUEUE_ZERO_MIX_META_KEY = "queue_zero_mix"

FEED_ITEMS_MAX_BYTES = 4 * 1024 * 1024
FEED_ITEMS_MAX_COUNT = 200
FEED_ITEM_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
FEED_ITEM_KINDS = ("news", "photo")
FEED_VOTE_VALUES = ("up", "down", "clear", "seen")
FEED_NOTE_MAX = 240
FEED_REASONS = ("topic", "hide", "too_short", "other")
FEED_QUALITY_FLAGS = ("broken_text",)
FEED_ITEM_TITLE_MAX = 200
FEED_ITEM_SOURCE_MAX = 80
FEED_ITEM_URL_MAX = 2048
FEED_ITEM_TEASER_MAX = 360
FEED_ITEM_BODY_MAX = 40_000
FEED_ITEM_PUBLISHED_MAX = 40
FEED_ITEM_MAX_TAGS = 12
FEED_ITEM_TAG_MAX = 32
FEED_BODY_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def validate_queue_zero_mix(raw: Any) -> Dict[str, int]:
    """Validate Queue-Zero Mix weights: exact keys balance/news/photos, ints 0..100, sum == 100."""
    if not isinstance(raw, dict):
        raise ValueError("mix must be a JSON object")
    extra = set(raw.keys()) - set(QUEUE_ZERO_MIX_KEYS)
    missing = set(QUEUE_ZERO_MIX_KEYS) - set(raw.keys())
    if extra or missing:
        raise ValueError("mix must have exact keys: balance, news, photos")
    out: Dict[str, int] = {}
    for k in QUEUE_ZERO_MIX_KEYS:
        v = raw.get(k)
        if isinstance(v, bool) or not isinstance(v, int):
            raise ValueError(f"{k} weight must be an integer 0..100")
        if v < 0 or v > 100:
            raise ValueError(f"{k} weight must be between 0 and 100")
        out[k] = v
    if sum(out.values()) != 100:
        raise ValueError("mix weights must sum to 100")
    return out


def parse_queue_zero_mix(raw: Any) -> Dict[str, int]:
    """Fail-closed reader for persisted queue_zero_mix JSON; returns default 100/0/0 on any defect."""
    if isinstance(raw, str):
        raw = raw.strip()
        if not raw:
            return dict(DEFAULT_QUEUE_ZERO_MIX)
        try:
            raw = json.loads(raw)
        except ValueError:
            return dict(DEFAULT_QUEUE_ZERO_MIX)
    try:
        return validate_queue_zero_mix(raw)
    except ValueError:
        return dict(DEFAULT_QUEUE_ZERO_MIX)


_FEED_HTTP_PREFIX_RE = re.compile(r"^https?://", re.IGNORECASE)
_FEED_ENCODED_BSLASH_RE = re.compile(r"%5c", re.IGNORECASE)
_FEED_PORT_DIGITS_RE = re.compile(r"^[0-9]{1,5}$")


def sanitize_feed_url(raw: Any) -> Optional[str]:
    """Strictly allow literal http:// or https:// URLs with valid authority/port and no backslashes or userinfo."""
    if not isinstance(raw, str):
        return None
    url = raw.strip()
    if (
        not url
        or len(url) > FEED_ITEM_URL_MAX
        or not _FEED_HTTP_PREFIX_RE.match(url)
        or BALANCE_NOTE_CONTROL_RE.search(url)
        or any(ch.isspace() for ch in url)
        or "\\" in url
        or _FEED_ENCODED_BSLASH_RE.search(url)
    ):
        return None
    after_scheme = url[url.index("://") + 3 :]
    authority = re.split(r"[/?#]", after_scheme, maxsplit=1)[0]
    if not authority or "@" in authority:
        return None
    if authority.startswith("["):
        end_br = authority.find("]")
        if end_br < 2:
            return None
        rest_auth = authority[end_br + 1 :]
        if rest_auth:
            if not rest_auth.startswith(":"):
                return None
            raw_port = rest_auth[1:]
            if not _FEED_PORT_DIGITS_RE.fullmatch(raw_port) or not (1 <= int(raw_port) <= 65535):
                return None
    elif ":" in authority:
        _, raw_port = authority.split(":", 1)
        if not _FEED_PORT_DIGITS_RE.fullmatch(raw_port) or not (1 <= int(raw_port) <= 65535):
            return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https"):
        return None
    if not parts.netloc or not parts.hostname:
        return None
    if parts.username is not None or parts.password is not None:
        return None
    if port is not None and not (1 <= port <= 65535):
        return None
    return url


def _feed_single_line(raw: Any, max_len: int, *, required: bool) -> Optional[str]:
    if raw is None and not required:
        return ""
    if not isinstance(raw, str):
        return None
    clean = " ".join(BALANCE_NOTE_CONTROL_RE.sub(" ", raw).split()).strip()
    if required and not clean:
        return None
    return clean[:max_len]


def _feed_images(raw: Any) -> list[dict]:
    if not isinstance(raw, list) or len(raw) > MAX_FIGURES:
        return []
    images = []
    for image in raw:
        if not isinstance(image, dict):
            continue
        image_id = image.get("id")
        if not isinstance(image_id, str) or not IMAGE_ID.fullmatch(image_id):
            continue
        if any(type(image.get(key)) is not int or not 48 <= image[key] <= 1600 for key in ("w", "h")):
            continue
        if type(image.get("alpha")) is not bool:
            continue
        alt, caption = image.get("alt"), image.get("caption")
        if not isinstance(alt, str) or len(alt) > 200 or not isinstance(caption, str) or len(caption) > 300:
            continue
        clean = {key: image[key] for key in ("id", "w", "h", "alpha")}
        clean["alt"] = _feed_single_line(alt, 200, required=False)
        clean["caption"] = _feed_single_line(caption, 300, required=False)
        if type(image.get("density")) is int and image["density"] == 2:
            clean["density"] = 2
        images.append(clean)
    return images


def _feed_body_md(raw: Any, *, pending_images: bool) -> Optional[str]:
    if raw is None or raw == "":
        return ""
    if not isinstance(raw, str):
        return None
    if FEED_BODY_CONTROL_RE.search(raw):
        return None
    md = raw[:FEED_ITEM_BODY_MAX]
    if not pending_images and "(rimg:" in md:
        md = "\n".join(line for line in md.split("\n")
                       if not (token := IMAGE_TOKEN.fullmatch(line)) or IMAGE_ID.fullmatch(token[2]))
    return md


def parse_feed_items(raw: Any, *, pending_images: bool = False) -> List[Dict[str, Any]]:
    """Sanitize a feed_items.json payload into at most FEED_ITEMS_MAX_COUNT safe items; fail-closed per entry."""
    if isinstance(raw, dict):
        items_in = raw.get("items")
    elif isinstance(raw, list):
        items_in = raw
    else:
        return []
    if not isinstance(items_in, list):
        return []

    out: List[Dict[str, Any]] = []
    seen_ids: set = set()
    for entry in items_in:
        if len(out) >= FEED_ITEMS_MAX_COUNT:
            break
        if not isinstance(entry, dict):
            continue
        item_id = entry.get("id")
        if not isinstance(item_id, str) or not FEED_ITEM_ID_RE.fullmatch(item_id) or item_id in seen_ids:
            continue
        kind = entry.get("kind")
        if kind not in FEED_ITEM_KINDS:
            continue
        title = _feed_single_line(entry.get("title"), FEED_ITEM_TITLE_MAX, required=True)
        if title is None:
            continue
        source = _feed_single_line(entry.get("source"), FEED_ITEM_SOURCE_MAX, required=False)
        if source is None:
            continue
        tier = entry.get("tier", "")
        if tier not in ("", "pinned", "discovery"):
            continue
        via = _feed_single_line(entry.get("via"), 60, required=False)
        if via is None:
            continue
        raw_url = entry.get("url")
        if kind == "news":
            clean_url = sanitize_feed_url(raw_url)
            if clean_url is None:
                continue
        else:
            if raw_url is None or raw_url == "":
                clean_url = ""
            else:
                clean_url = sanitize_feed_url(raw_url)
                if clean_url is None:
                    continue
        teaser = _feed_single_line(entry.get("teaser"), FEED_ITEM_TEASER_MAX, required=False)
        if teaser is None:
            continue
        body_md = _feed_body_md(entry.get("body_md"), pending_images=pending_images)
        if body_md is None:
            continue
        published_at = _feed_single_line(entry.get("published_at"), FEED_ITEM_PUBLISHED_MAX, required=False)
        if published_at is None:
            continue
        raw_rm = entry.get("read_min", 3)
        if isinstance(raw_rm, bool) or not isinstance(raw_rm, int):
            continue
        read_min = max(1, min(120, raw_rm))
        raw_tags = entry.get("tags", [])
        tags: List[str] = []
        if isinstance(raw_tags, list):
            for t in raw_tags[:FEED_ITEM_MAX_TAGS]:
                ct = _feed_single_line(t, FEED_ITEM_TAG_MAX, required=False)
                if ct:
                    tags.append(ct)
        seen_ids.add(item_id)
        out.append({
            "id": item_id,
            "kind": kind,
            "title": title,
            "source": source,
            "author": _feed_single_line(entry.get("author"), FEED_ITEM_SOURCE_MAX, required=False) or "",
            "tier": tier,
            "via": via,
            "url": clean_url,
            "teaser": teaser,
            "body_md": body_md,
            "published_at": published_at,
            "read_min": read_min,
            "tags": tags,
            **({"images": images} if (images := _feed_images(entry.get("images"))) else {}),
        })
    return out


def feed_vote_summary(conn: sqlite3.Connection) -> Dict[str, Dict[str, Any]]:
    cols = {row[1] for row in conn.execute("PRAGMA table_info(feed_votes)")}
    if not cols:
        return {}
    fields = "quality_flag, mute_key" if "quality_flag" in cols else "'', ''"
    summary: Dict[str, Dict[str, Any]] = {}
    for item_id, vote, quality_flag, mute_key in conn.execute(
        f"SELECT item_id, vote, {fields} FROM feed_votes ORDER BY id"
    ):
        if vote != "seen":
            summary[item_id] = {
                "seen": True, "vote": None if vote == "clear" else vote,
                "quality_flag": quality_flag, "mute_key": mute_key,
            }
        else:
            summary.setdefault(item_id, {"seen": True, "vote": None, "quality_flag": "", "mute_key": ""})
    return summary


def feed_mute_key(item: Dict[str, Any]) -> str:
    if item.get("tier") == "discovery":
        domain = (urlsplit(item["url"]).hostname or "").lower().removeprefix("www.")
        return f"domain:{domain}"
    slug, _, digest = item["id"].rpartition("-")
    if slug and re.fullmatch(r"[0-9a-f]{10}", digest):
        return f"source:{slug}"
    return f"publication:{item.get('source', '').casefold()}"


def read_feed_items(path: Path) -> List[Dict[str, Any]]:
    """Fail-closed reader for feed_items.json (rejects symlinks, loose modes, >4 MiB, or bad JSON)."""
    raw = read_private_json(path, FEED_ITEMS_MAX_BYTES)
    if raw is None:
        return []
    return parse_feed_items(raw)


load_feed_items = read_feed_items
