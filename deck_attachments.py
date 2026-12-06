"""Upload attachment decoding, validation, and atomic disk staging helpers for Steer."""

from __future__ import annotations

import base64
import hashlib
import os
import re
import secrets
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import desk_d

ALLOWED_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".heic", ".svg"})
ALLOWED_VIDEO_EXTS = frozenset({".mp4", ".mov", ".webm", ".m4v"})
ALLOWED_DIAGRAM_EXTS = frozenset({".html", ".htm"})
ALLOWED_MEDIA_EXTS = ALLOWED_IMAGE_EXTS | ALLOWED_VIDEO_EXTS | ALLOWED_DIAGRAM_EXTS
ALLOWED_UPLOAD_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".heic"})
ALLOWED_UPLOAD_TEXT_EXTS = frozenset({".md", ".markdown", ".txt"})
ALLOWED_UPLOAD_EXTS = ALLOWED_UPLOAD_IMAGE_EXTS | ALLOWED_UPLOAD_TEXT_EXTS
MAX_POST_BYTES = 64 * 1024
MAX_DUMP_POST_BYTES = 10 * 1024 * 1024
MAX_UPLOAD_FILE_BYTES = 5 * 1024 * 1024
MAX_UPLOAD_COUNT = 4


def resolve_explicit_attachment_owner(text: str, explicit_owner: Optional[str] = None) -> Optional[str]:
    """Resolve a single operator-confirmed recipient owner (never inferred via classifier) for attachments."""
    if explicit_owner:
        cand = str(explicit_owner).strip().lower()
        cand = desk_d.PREFIX_TO_OWNER.get(cand, cand)
        if cand in desk_d.OWNERS:
            return cand
        return None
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
        try:
            blob = base64.b64decode(raw_b64, validate=True)
        except Exception as exc:
            raise ValueError("invalid base64 attachment") from exc
        if len(blob) > MAX_UPLOAD_FILE_BYTES:
            raise ValueError(f"{clean_name} exceeds {MAX_UPLOAD_FILE_BYTES // (1024 * 1024)} MiB limit")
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
            full_txt = blob.decode("utf-8", errors="replace").strip()
            if full_txt:
                # Keep full untruncated text for credential screening BEFORE any display truncation
                full_text_blobs.append(full_txt)
                disp_txt = full_txt if len(full_txt) <= 12000 else (full_txt[:12000] + "\n...[truncated; full file attached]")
                inline_notes.append(f"--- Attached: {clean_name} ---\n{disp_txt}")
    return decoded, inline_notes, full_text_blobs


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
