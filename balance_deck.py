"""Pure Balance Deck catalog parser and private JSON reader for Steer."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import Any, Dict, List, Optional

import desk_d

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
