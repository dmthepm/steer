"""Upload attachment decoding, validation, and atomic disk staging helpers for Steer."""

from __future__ import annotations

import base64
import hashlib
import io
import os
import re
import secrets
import struct
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import desk_d

ALLOWED_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".heic", ".svg"})
ALLOWED_VIDEO_EXTS = frozenset({".mp4", ".mov", ".webm", ".m4v"})
ALLOWED_DIAGRAM_EXTS = frozenset({".html", ".htm"})
ALLOWED_MEDIA_EXTS = ALLOWED_IMAGE_EXTS | ALLOWED_VIDEO_EXTS | ALLOWED_DIAGRAM_EXTS
ALLOWED_UPLOAD_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".heic"})
ALLOWED_UPLOAD_TEXT_EXTS = frozenset({".md", ".markdown", ".txt", ".csv", ".json"})
ALLOWED_UPLOAD_DOC_EXTS = frozenset({".pdf", ".docx", ".xlsx", ".pptx"})
ALLOWED_UPLOAD_EXTS = ALLOWED_UPLOAD_IMAGE_EXTS | ALLOWED_UPLOAD_TEXT_EXTS | ALLOWED_UPLOAD_DOC_EXTS
MAX_POST_BYTES = 64 * 1024
MAX_DUMP_POST_BYTES = 30 * 1024 * 1024
MAX_UPLOAD_TOTAL_BYTES = 20 * 1024 * 1024
MAX_UPLOAD_FILE_BYTES = 10 * 1024 * 1024
MAX_UPLOAD_COUNT = 4
FILE_TEXT_CUT = "\n...[truncated; full file attached]"


def _safe_zip_member_name(name: str) -> bool:
    """Refuse absolute, backslash, traversal, control-char, or empty ZIP member paths."""
    if not name or "\\" in name or name.startswith("/") or any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        return False
    trimmed = name[:-1] if name.endswith("/") else name
    if not trimmed:
        return False
    parts = trimmed.split("/")
    if any(part in ("", ".", "..") or ":" in part for part in parts):
        return False
    return True


def validate_document(ext: str, blob: bytes) -> None:
    """Inspect signatures and OOXML directory metadata only; never extract ZIP members."""
    if ext == ".pdf":
        if not blob.startswith(b"%PDF-"):
            raise ValueError("invalid PDF attachment")
    elif ext in (".docx", ".xlsx", ".pptx"):
        if not blob.startswith(b"PK\x03\x04"):
            raise ValueError("invalid Office attachment")
        root = {".docx": "word/", ".xlsx": "xl/", ".pptx": "ppt/"}[ext]
        try:
            with zipfile.ZipFile(io.BytesIO(blob)) as archive:
                members = archive.infolist()
                names = {member.filename for member in members}
                if (len(members) > 2000 or len(names) != len(members) or "[Content_Types].xml" not in names
                        or not any(name.startswith(root) and not name.endswith("/") for name in names)):
                    raise ValueError("invalid Office attachment metadata")
                for member in members:
                    if not _safe_zip_member_name(member.filename):
                        raise ValueError("invalid Office attachment metadata")
                    if ((member.external_attr >> 16) & 0o170000) == 0o120000:
                        raise ValueError("invalid Office attachment metadata")
                    if member.flag_bits & 1 or member.compress_size < 0:
                        raise ValueError("invalid Office attachment metadata")
                    off = member.header_offset
                    if off < 0 or off + 30 > archive.start_dir:
                        raise ValueError("invalid Office attachment metadata")
                    (
                        sig, _ver, loc_flags, loc_method, _t, _d, _crc, _csize, _usize,
                        loc_name_len, loc_extra_len,
                    ) = struct.unpack_from("<4sHHHHHIIIHH", blob, off)
                    if sig != b"PK\x03\x04" or (loc_flags & 1):
                        raise ValueError("invalid Office attachment metadata")
                    if loc_flags != member.flag_bits or loc_method != member.compress_type:
                        raise ValueError("invalid Office attachment metadata")
                    name_start = off + 30
                    name_end = name_start + loc_name_len
                    data_start = name_end + loc_extra_len
                    data_end = data_start + member.compress_size
                    if data_end > archive.start_dir:
                        raise ValueError("invalid Office attachment metadata")
                    enc = "utf-8" if (loc_flags & 0x800) else "cp437"
                    try:
                        loc_name = blob[name_start:name_end].decode(enc)
                    except UnicodeDecodeError as exc:
                        raise ValueError("invalid Office attachment metadata") from exc
                    if loc_name != member.filename:
                        raise ValueError("invalid Office attachment metadata")
        except (zipfile.BadZipFile, OSError, EOFError, struct.error) as exc:
            raise ValueError("invalid Office attachment archive") from exc


def resolve_explicit_attachment_owner(text: str, explicit_owner: Optional[str] = None) -> Optional[str]:
    """Resolve a single operator-confirmed recipient owner (never inferred via classifier) for attachments."""
    if explicit_owner is not None:
        # The selector is a structured workspace id: an id of today's config exactly, or nothing. Aliases belong to
        # typed text only ("infra: ..."); `owner=infra` names no workspace and is never routed to ops.
        return desk_d.live_owner(explicit_owner)
    return desk_d.dump_prefix_owner(text)


def attachment_summary(decoded_files: List[Dict[str, Any]], link_urls: List[str]) -> str:
    """Fallback body when the operator sends only attachments: 'Attached shot.png, ENG-104 · comment'."""
    if decoded_files:
        names = [f["name"] for f in decoded_files] + [desk_d.attached_link_label(u) for u in link_urls]
        return "Attached " + ", ".join(names)
    return desk_d.attached_links_summary(link_urls)


def decode_dump_attachments(attachments: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[str], List[str]]:
    """Decode and validate attachments in memory BEFORE writing anything to disk or screening."""
    if not attachments:
        return [], [], []
    if len(attachments) > MAX_UPLOAD_COUNT:
        raise ValueError(f"at most {MAX_UPLOAD_COUNT} attachments allowed")
    decoded: List[Dict[str, Any]] = []
    inline_notes: List[str] = []
    full_text_blobs: List[str] = []
    total_bytes = 0
    for idx, att in enumerate(attachments):
        if not isinstance(att, dict):
            continue
        raw_name = str(att.get("name") or f"upload-{idx}.bin").strip()
        clean_name = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(raw_name).name).strip("._") or f"upload-{idx}"
        ext = Path(clean_name).suffix.lower()
        if ext not in ALLOWED_UPLOAD_EXTS:
            raise ValueError(f"unsupported attachment type: {ext or 'none'}")
        raw_b64 = str(att.get("data_b64") or "").strip()
        if not raw_b64:
            continue
        if len(raw_b64) > 4 * ((MAX_UPLOAD_FILE_BYTES + 2) // 3):
            raise ValueError("attachment exceeds 10 MiB limit")
        try:
            blob = base64.b64decode(raw_b64, validate=True)
        except Exception as exc:
            raise ValueError("invalid base64 attachment") from exc
        if len(blob) > MAX_UPLOAD_FILE_BYTES:
            raise ValueError(f"{clean_name} exceeds {MAX_UPLOAD_FILE_BYTES // (1024 * 1024)} MiB limit")
        total_bytes += len(blob)
        if total_bytes > MAX_UPLOAD_TOTAL_BYTES:
            raise ValueError("attachments exceed 20 MiB total limit")
        validate_document(ext, blob)
        sha = hashlib.sha256(blob).hexdigest()
        is_img = ext in ALLOWED_UPLOAD_IMAGE_EXTS
        decoded.append({
            "idx": idx,
            "name": clean_name,
            "ext": ext,
            "blob": blob,
            "size": len(blob),
            "sha256": sha,
            "is_image": is_img,
        })
        if ext in ALLOWED_UPLOAD_TEXT_EXTS:
            if b"\x00" in blob:
                raise ValueError(f"{clean_name} must be valid UTF-8 text")
            try:
                full_txt = blob.decode("utf-8").strip()
            except UnicodeDecodeError as exc:
                raise ValueError(f"{clean_name} must be valid UTF-8 text") from exc
            if full_txt:
                # Keep full untruncated text for credential screening BEFORE any display truncation
                full_text_blobs.append(full_txt)
                disp_txt = full_txt if len(full_txt) <= 12000 else (full_txt[:12000] + FILE_TEXT_CUT)
                inline_notes.append(f"--- Attached: {clean_name} ---\n{disp_txt}")
    return decoded, inline_notes, full_text_blobs


def add_file_text(text: str, decoded_files: List[Dict[str, Any]], inline_notes: List[str]) -> str:
    """The operator's TEXT, then the attached text files' contents and every file's name, in one bounded message.
    TEXT is never cut. File text that does not fit is shortened and says so: the file itself is sent whole."""
    names = f"\n\n[Attached files: {', '.join(f['name'] for f in decoded_files)}]" if decoded_files else ""
    room = desk_d.MAX_INBOUND_DUMP_TEXT - len(text) - len(names)
    for idx, note in enumerate(inline_notes):
        share = room // (len(inline_notes) - idx) - 2
        if len(note) > share:
            if share < 200:
                continue
            note = note[: share - len(FILE_TEXT_CUT)] + FILE_TEXT_CUT
        text += f"\n\n{note}"
        room -= len(note) + 2
    return text.strip() + names


def cleanup_staged_files(db_path: Path, saved_files: List[Dict[str, Any]]) -> None:
    """Remove staged upload files and empty batch directory when a transaction fails before commit."""
    if not saved_files:
        return
    uploads_root = (db_path.parent / "uploads").resolve()
    parents: set[Path] = set()
    for f in saved_files:
        raw_p = f.get("path")
        if not raw_p:
            continue
        try:
            p = Path(str(raw_p))
            if p.is_symlink():
                continue
            resolved = p.resolve(strict=False)
            if uploads_root in resolved.parents:
                if resolved.is_file():
                    resolved.unlink(missing_ok=True)
                parents.add(resolved.parent)
        except OSError:
            pass
    for parent in parents:
        if parent != uploads_root and uploads_root in parent.parents:
            try:
                parent.rmdir()
            except OSError:
                pass


def local_files_block(saved_files: List[Dict[str, Any]]) -> str:
    paths_line = "\n".join(f"  - {f['path']}" for f in saved_files)
    return f"\nLocal attached files:\n{paths_line}"


def local_files_block_chars(db_path: Path, decoded: List[Dict[str, Any]]) -> int:
    """Exact length of the local-files prompt block persist_dump_attachments will produce (pre-staging)."""
    batch_dir = db_path.parent / "uploads" / f"{int(time.time())}-{'0' * 8}"
    return len(local_files_block([
        {"path": str(batch_dir / f"{item['idx'] + 1}-{item['name']}")} for item in decoded
    ]))


def persist_dump_attachments(db_path: Path, decoded: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not decoded:
        return []
    batch_dir = db_path.parent / "uploads" / f"{int(time.time())}-{secrets.token_hex(4)}"
    saved_meta: List[Dict[str, Any]] = []
    created_paths: List[Dict[str, Any]] = []
    batch_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(batch_dir.parent, 0o700)
        os.chmod(batch_dir, 0o700)
    except OSError:
        pass
    try:
        for item in decoded:
            dest = batch_dir / f"{item['idx'] + 1}-{item['name']}"
            # Register path BEFORE creation so any partial write or fchmod failure cleans up the current file too
            created_paths.append({"path": str(dest)})
            fd = os.open(str(dest), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, "wb") as fh:
                    fd = -1
                    fh.write(item["blob"])
            finally:
                if fd >= 0:
                    os.close(fd)
            saved_meta.append({
                "path": str(dest),
                "name": item["name"],
                "is_image": item["is_image"],
                "size": item["size"],
                "sha256": item["sha256"],
            })
    except Exception:
        cleanup_staged_files(db_path, created_paths)
        try:
            batch_dir.rmdir()
        except OSError:
            pass
        raise
    return saved_meta
