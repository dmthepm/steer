#!/usr/bin/env python3
"""/media/...?v=preview: a smaller WebP of a large raster attachment, the original untouched on disk.

Every other request, and every preview that cannot be made safely and clearly smaller, gets the original,
tagged X-Steer-Media-Variant: original, with the same no-store, nosniff and auth as before."""
from __future__ import annotations

import http.client
import io
import os
import socket
import stat
import struct
import tempfile
import threading
import unittest
import zlib
from pathlib import Path
from unittest import mock

import deck_pwa
import desk_d
import media_preview

try:
    from PIL import Image
except Exception:  # pragma: no cover - Pillow is optional for Steer
    Image = None

TOKEN = "test-media-preview-token-123456"
NEEDS_WEBP = unittest.skipUnless(media_preview.HAS_WEBP, "Pillow with WebP is not installed")


def noise_png(width: int, height: int, mode: str = "RGB") -> bytes:
    im = Image.frombytes(mode, (width, height), os.urandom(width * height * len(mode)))
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()


def png_chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)


def header_only_png(width: int, height: int, pad: int = 130_000) -> bytes:
    """A PNG whose header claims width x height, with a scrap of pixel data: opening reads the header only."""
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", ihdr) + png_chunk(b"IDAT", zlib.compress(b"\x00" * 64))
            + png_chunk(b"IEND", b"") + b"\x00" * pad)


class MediaPreviewServerTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        db_path = self.root / "desk.db"
        daemon = desk_d.DeskDaemon(db_path=db_path)
        daemon.close()
        self.app = deck_pwa.DeckApp(db_path=db_path, token=TOKEN, config={"app_name": "Steer", "owner_name": "Operator"})
        self.files = {}
        self.app.media_file = lambda item_id, idx=0: self.files.get((item_id, idx))
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        sock.close()
        server = deck_pwa.ThreadingHTTPServer(("127.0.0.1", self.port), deck_pwa.make_handler(self.app))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        media_preview._SKIP.clear()
        self.addCleanup(media_preview._SKIP.clear)
        self.cache_dir = self.root / media_preview.CACHE_DIRNAME

    def attach(self, name: str, data: bytes, idx: int = 0) -> Path:
        path = self.root / "media" / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(data)
        self.files[(7, idx)] = path
        return path

    def request(self, method: str, target: str, headers=None, auth=True):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        hdrs = dict(headers or {})
        if auth:
            hdrs["Authorization"] = f"Bearer {TOKEN}"
        conn.request(method, target, headers=hdrs)
        resp = conn.getresponse()
        body = resp.read()
        conn.close()
        return resp, body

    def assert_original(self, target: str, original: bytes, ctype: str) -> None:
        resp, body = self.request("GET", target)
        self.assertEqual(resp.status, 200, target)
        self.assertEqual(body, original, target)
        self.assertEqual(resp.getheader("Content-Type"), ctype, target)
        self.assertEqual(resp.getheader("X-Steer-Media-Variant"), "original", target)
        self.assertEqual(resp.getheader("Cache-Control"), "no-store", target)
        self.assertEqual(resp.getheader("X-Content-Type-Options"), "nosniff", target)

    @NEEDS_WEBP
    def test_a_large_png_preview_is_a_smaller_webp_cached_privately_and_reused(self) -> None:
        original = noise_png(1170, 900)
        path = self.attach("shot.png", original)
        self.assertGreater(len(original), media_preview.MIN_SOURCE_BYTES)
        with mock.patch.object(media_preview, "_encode", wraps=media_preview._encode) as encode:
            resp, body = self.request("GET", "/media/7/0?v=preview")
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.getheader("Content-Type"), "image/webp")
            self.assertEqual(resp.getheader("X-Steer-Media-Variant"), "preview")
            self.assertEqual(resp.getheader("Cache-Control"), "no-store")
            self.assertEqual(resp.getheader("X-Content-Type-Options"), "nosniff")
            self.assertEqual(int(resp.getheader("Content-Length")), len(body))
            self.assertLess(len(body), len(original) * media_preview.KEEP_RATIO)
            with Image.open(io.BytesIO(body)) as im:
                self.assertEqual(im.format, "WEBP")
                self.assertEqual(im.size, (780, 600))
            resp2, body2 = self.request("GET", "/media/7/0?v=preview")
            self.assertEqual((resp2.getheader("X-Steer-Media-Variant"), body2), ("preview", body))
            self.assertEqual(encode.call_count, 1, "the second request is served from the disk cache")
        self.assertEqual(path.read_bytes(), original, "the attachment on disk is untouched")
        self.assertEqual(stat.S_IMODE(self.cache_dir.stat().st_mode), 0o700)
        cached = list(self.cache_dir.iterdir())
        self.assertEqual([p.name for p in cached], [media_preview.cache_name(path.stat())])
        self.assertEqual(stat.S_IMODE(cached[0].stat().st_mode), 0o600)
        self.assertEqual(cached[0].read_bytes(), body)
        # The canonical URL, and any other query, stay the original.
        for target in ("/media/7/0", "/media/7/0?v=evil", "/media/7/0?v=preview&v=preview", "/media/7/0?V=preview"):
            self.assert_original(target, original, "image/png")

    @NEEDS_WEBP
    def test_head_and_range_work_on_the_preview(self) -> None:
        self.attach("shot.png", noise_png(1170, 900))
        _, full = self.request("GET", "/media/7/0?v=preview")
        resp, body = self.request("HEAD", "/media/7/0?v=preview")
        self.assertEqual((resp.status, body), (200, b""))
        self.assertEqual(resp.getheader("Content-Type"), "image/webp")
        self.assertEqual(int(resp.getheader("Content-Length")), len(full))
        self.assertEqual(resp.getheader("X-Steer-Media-Variant"), "preview")
        resp, body = self.request("GET", "/media/7/0?v=preview", headers={"Range": "bytes=0-9"})
        self.assertEqual(resp.status, 206)
        self.assertEqual(body, full[:10])
        self.assertEqual(resp.getheader("Content-Range"), f"bytes 0-9/{len(full)}")
        self.assertEqual(resp.getheader("X-Steer-Media-Variant"), "preview")
        resp, _ = self.request("HEAD", "/media/7/0?v=preview", auth=False)
        self.assertEqual(resp.status, 401, "a preview needs the same auth")

    @NEEDS_WEBP
    def test_small_vector_document_and_video_attachments_are_always_the_original(self) -> None:
        small = noise_png(120, 100)
        self.assertLessEqual(len(small), media_preview.MIN_SOURCE_BYTES)
        self.attach("small.png", small, 0)
        svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="10" height="10"/></svg>' + b" " * 130_000
        self.attach("big.svg", svg, 1)
        html = b"<!doctype html><p>hi</p>" + b" " * 130_000
        self.attach("page.html", html, 2)
        mp4 = (20).to_bytes(4, "big") + b"ftypisom\x00\x00\x02\x00isom" + b"\x00" * 130_000
        self.attach("clip.mp4", mp4, 3)
        with mock.patch.object(media_preview, "_encode") as encode:
            self.assert_original("/media/7/0?v=preview", small, "image/png")
            self.assert_original("/media/7/1?v=preview", svg, "image/svg+xml")
            self.assert_original("/media/7/2?v=preview", html, "text/html; charset=utf-8")
            self.assert_original("/media/7/3?v=preview", mp4, "video/mp4")
            encode.assert_not_called()
        self.assertFalse(self.cache_dir.exists())

    @NEEDS_WEBP
    def test_a_preview_not_clearly_smaller_serves_the_original_and_is_not_encoded_again(self) -> None:
        original = noise_png(1170, 900)
        self.attach("shot.png", original)
        with mock.patch.object(media_preview, "KEEP_RATIO", 0.001), \
                mock.patch.object(media_preview, "_encode", wraps=media_preview._encode) as encode:
            self.assert_original("/media/7/0?v=preview", original, "image/png")
            self.assert_original("/media/7/0?v=preview", original, "image/png")
        self.assertEqual(encode.call_count, 1)
        self.assertEqual(list(self.cache_dir.iterdir()), [], "nothing larger is kept on disk")

    @NEEDS_WEBP
    def test_decompression_bombs_and_corrupt_images_fail_safe_to_the_original(self) -> None:
        cases = {
            "bomb.png": header_only_png(10_000, 6_000),  # 60 MP: over our 50 MP cap, under Pillow's own
            "huge.png": header_only_png(20_000, 20_000),  # 400 MP: Pillow refuses at open
            "corrupt.png": header_only_png(1_000, 1_000),  # a real header, pixel data cut short
        }
        for idx, (name, data) in enumerate(cases.items()):
            self.attach(name, data, idx)
        # exif_transpose is the first step that decodes pixels: only the image with a sane header gets there.
        with mock.patch.object(media_preview.ImageOps, "exif_transpose", wraps=media_preview.ImageOps.exif_transpose) as decode:
            for idx, (name, data) in enumerate(cases.items()):
                self.assert_original(f"/media/7/{idx}?v=preview", data, "image/png")
        self.assertEqual([c.args[0].size for c in decode.call_args_list], [(1_000, 1_000)])
        self.assertEqual(list(self.cache_dir.iterdir()), [])

    @NEEDS_WEBP
    def test_a_symlinked_cache_dir_or_cached_file_fails_safe_to_the_original(self) -> None:
        original = noise_png(1170, 900)
        path = self.attach("shot.png", original)
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir(mode=0o700)  # private too: only the no-follow open refuses it
        self.cache_dir.symlink_to(elsewhere, target_is_directory=True)
        self.assert_original("/media/7/0?v=preview", original, "image/png")
        self.assertEqual(list(elsewhere.iterdir()), [], "nothing is written through the link")
        self.cache_dir.unlink()
        self.cache_dir.mkdir(mode=0o700)
        target = self.root / "target.webp"
        target.write_bytes(b"RIFF....WEBP")
        (self.cache_dir / media_preview.cache_name(path.stat())).symlink_to(target)
        self.assert_original("/media/7/0?v=preview", original, "image/png")
        self.assertEqual(target.read_bytes(), b"RIFF....WEBP")

    @NEEDS_WEBP
    def test_a_cache_dir_open_to_others_is_not_used(self) -> None:
        original = noise_png(1170, 900)
        self.attach("shot.png", original)
        self.cache_dir.mkdir(mode=0o700)
        os.chmod(self.cache_dir, 0o755)
        self.assert_original("/media/7/0?v=preview", original, "image/png")
        self.assertEqual(list(self.cache_dir.iterdir()), [])

    @NEEDS_WEBP
    def test_busy_encoders_serve_the_original_now_and_the_preview_later(self) -> None:
        original = noise_png(1170, 900)
        self.attach("shot.png", original)
        with mock.patch.object(media_preview._ENCODE_SEM, "acquire", return_value=False):
            self.assert_original("/media/7/0?v=preview", original, "image/png")
        resp, _ = self.request("GET", "/media/7/0?v=preview")
        self.assertEqual(resp.getheader("X-Steer-Media-Variant"), "preview", "busy is not remembered as unpreviewable")

    def test_without_pillow_webp_a_preview_request_gets_the_original(self) -> None:
        original = b"\x89PNG\r\n\x1a\n" + b"\x00" * 200_000
        self.attach("shot.png", original)
        with mock.patch.object(media_preview, "HAS_WEBP", False):
            self.assert_original("/media/7/0?v=preview", original, "image/png")
        self.assertFalse(self.cache_dir.exists())


@NEEDS_WEBP
class MediaPreviewEncodeTests(unittest.TestCase):
    def preview_of(self, data: bytes) -> "Image.Image":
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src"
            src.write_bytes(data)
            fd = os.open(src, os.O_RDONLY)
            try:
                out = media_preview._encode(fd, len(data))
            finally:
                os.close(fd)
        self.assertIsNotNone(out)
        im = Image.open(io.BytesIO(out))
        im.load()
        return im

    def test_a_rotated_phone_photo_stays_upright(self) -> None:
        im = Image.frombytes("RGB", (1000, 400), os.urandom(1000 * 400 * 3))
        exif = im.getexif()
        exif[0x0112] = 6  # rotate 90 CW to display
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=95, exif=exif)
        with mock.patch.object(media_preview, "KEEP_RATIO", 10):
            self.assertEqual(self.preview_of(buf.getvalue()).size, (400, 1000))

    def test_transparency_is_kept_and_narrow_images_are_not_upscaled(self) -> None:
        with mock.patch.object(media_preview, "KEEP_RATIO", 10):
            rgba = self.preview_of(noise_png(600, 300, "RGBA"))
            self.assertEqual((rgba.size, rgba.mode), ((600, 300), "RGBA"))
            pal = Image.new("P", (900, 90))
            pal.info["transparency"] = 0
            buf = io.BytesIO()
            pal.save(buf, "PNG", transparency=0)
            self.assertEqual(self.preview_of(buf.getvalue()).mode, "RGBA")
            self.assertEqual(self.preview_of(noise_png(900, 90, "L")).size, (780, 78))


class MediaPreviewCacheTests(unittest.TestCase):
    def test_wants_preview_only_for_one_exact_v_preview(self) -> None:
        self.assertTrue(media_preview.wants_preview("v=preview"))
        for q in ("", "v=evil", "v=", "v=preview&v=preview", "V=preview", "v=Preview", "x=preview"):
            self.assertFalse(media_preview.wants_preview(q), q)

    def test_prune_keeps_the_newest_within_count_and_bytes_and_ignores_links(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            for n in range(6):
                p = d / f"{n}.webp"
                p.write_bytes(b"x" * 100)
                os.utime(p, ns=(n * 10**9, n * 10**9))
            (d / "keep.txt").write_bytes(b"x" * 1000)
            outside = d.parent / f"{d.name}-outside.webp"
            outside.write_bytes(b"x")
            self.addCleanup(outside.unlink)
            (d / "link.webp").symlink_to(outside)
            dfd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with mock.patch.object(media_preview, "CACHE_MAX_FILES", 4):
                    media_preview.prune(dfd)
                self.assertEqual(sorted(p.name for p in d.glob("*.webp")), ["2.webp", "3.webp", "4.webp", "5.webp", "link.webp"])
                with mock.patch.object(media_preview, "CACHE_MAX_BYTES", 250):
                    media_preview.prune(dfd, keep="2.webp")
                self.assertEqual(sorted(p.name for p in d.glob("*.webp")), ["2.webp", "5.webp", "link.webp"])
            finally:
                os.close(dfd)
            self.assertTrue((d / "keep.txt").exists())
            self.assertTrue(outside.exists(), "a link is never followed or removed")


if __name__ == "__main__":
    unittest.main()
