#!/usr/bin/env python3
"""Unit & HTTP tests for local Empty-Deck Mix photo storage and /api/photos endpoints."""

from __future__ import annotations

import base64
import io
import json
import os
import stat
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import warnings
import zlib
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_pwa
import mix_photos

MINIMAL_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAEElEQVR4nGP4z8AARAwQCgAf7gP9i18U1AAAAABJRU5ErkJggg=="
)


def _png_header_only(width: int, height: int) -> bytes:
    """A structurally valid PNG whose IHDR declares width x height but carries almost no pixel data."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        return len(data).to_bytes(4, "big") + tag + data + zlib.crc32(tag + data).to_bytes(4, "big")
    ihdr = width.to_bytes(4, "big") + height.to_bytes(4, "big") + bytes([8, 2, 0, 0, 0])
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(b"\x00" * 16)) + chunk(b"IEND", b"")


def _jpeg_with_exif(width: int = 2400, height: int = 1200) -> bytes:
    """Create a real JPEG containing EXIF GPS/camera metadata when PIL is installed."""
    assert mix_photos.Image is not None
    img = mix_photos.Image.new("RGB", (width, height), (40, 80, 120))
    exif = img.getexif()
    exif[271] = "SecretCameraMake"
    exif[272] = "SecretCameraModel"
    exif[34853] = {2: (37.0, 45.0, 0.0)}  # GPSInfo tag
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif.tobytes(), quality=85)
    return buf.getvalue()


class MixPhotosStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="steer-photos-")
        self.addCleanup(self.tmp.cleanup)
        self.state_dir = Path(self.tmp.name) / "state"
        self.state_dir.mkdir(mode=0o700)
        os.chmod(self.state_dir, 0o700)

    def test_upload_strips_exif_resizes_and_sets_private_modes(self) -> None:
        if not mix_photos._HAS_PIL:
            self.skipTest("Pillow not installed")
        raw = _jpeg_with_exif(2400, 1200)
        self.assertIn(b"SecretCameraMake", raw)

        photo, count = mix_photos.store_photo(self.state_dir, raw)
        self.assertEqual(count, 1)
        self.assertRegex(photo["id"], mix_photos.PHOTO_ID_RE)
        self.assertEqual(photo["url"], f"/api/photos/{photo['id']}")
        self.assertEqual(photo["width"], 1600)
        self.assertEqual(photo["height"], 800)

        photos_dir = self.state_dir / "photos"
        self.assertEqual(stat.S_IMODE(photos_dir.stat().st_mode), 0o700)
        stored_file = photos_dir / f"{photo['id']}.jpg"
        self.assertTrue(stored_file.is_file())
        self.assertEqual(stat.S_IMODE(stored_file.stat().st_mode), 0o600)

        loaded = mix_photos.read_photo_bytes(self.state_dir, photo["id"])
        self.assertIsNotNone(loaded)
        assert loaded is not None
        out_bytes, ctype = loaded
        self.assertEqual(ctype, "image/jpeg")
        self.assertNotIn(b"SecretCameraMake", out_bytes)
        self.assertNotIn(b"SecretCameraModel", out_bytes)
        assert mix_photos.Image is not None
        with mix_photos.Image.open(io.BytesIO(out_bytes)) as parsed:
            self.assertEqual(len(parsed.getexif()), 0)
            self.assertEqual(parsed.size, (1600, 800))

    def test_rejects_svg_html_text_and_oversize_bytes(self) -> None:
        for bad in (
            b"",
            b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>",
            b"<!doctype html><html><body>hi</body></html>",
            b"just plain text not an image at all",
            b"\x89PNG\r\n\x1a\n" + b"x" * (mix_photos.MAX_RAW_IMAGE_BYTES + 1),
        ):
            with self.assertRaises(mix_photos.PhotoStoreError):
                mix_photos.validate_and_normalize_photo(bad)

    def test_fails_closed_without_pillow_and_writes_nothing(self) -> None:
        with mock.patch.object(mix_photos, "_HAS_PIL", False), \
                mock.patch.object(mix_photos, "Image", None), \
                mock.patch.object(mix_photos, "ImageOps", None):
            for raw in (MINIMAL_PNG, b"\xff\xd8\xff\xe0" + b"\x00" * 64):
                with self.assertRaises(mix_photos.PhotoUnavailableError) as ctx:
                    mix_photos.store_photo(self.state_dir, raw)
                self.assertIn("require Pillow", str(ctx.exception))
        photos_dir = self.state_dir / "photos"
        self.assertEqual(list(photos_dir.iterdir()) if photos_dir.exists() else [], [])
        self.assertEqual(mix_photos.list_photos(self.state_dir), [])

    def test_header_pixel_limit_rejected_before_decode(self) -> None:
        if not mix_photos._HAS_PIL:
            self.skipTest("Pillow not installed")
        Image = mix_photos.Image
        assert Image is not None
        cases = (
            (40_000_001, 1),   # exactly MAX_IMAGE_PIXELS + 1
            (8_000, 5_001),    # 1x-2x band where Pillow only warns
            (20_000, 20_000),  # >2x band where Pillow raises DecompressionBombError at open
        )
        for w, h in cases:
            raw = _png_header_only(w, h)
            with self.subTest(size=(w, h)), warnings.catch_warnings():
                warnings.simplefilter("error")
                with mock.patch.object(Image.Image, "load", side_effect=AssertionError("decoded")) as load, \
                        mock.patch.object(Image.Image, "verify", side_effect=AssertionError("verified")) as verify, \
                        mock.patch.object(mix_photos.ImageOps, "exif_transpose", side_effect=AssertionError("transposed")) as tr:
                    with self.assertRaises(mix_photos.PhotoStoreError) as ctx:
                        mix_photos.store_photo(self.state_dir, raw)
                self.assertIn("pixel limit", str(ctx.exception))
                load.assert_not_called()
                verify.assert_not_called()
                tr.assert_not_called()
        self.assertFalse((self.state_dir / "photos").exists())

        # The boundary itself passes the header gate (decode then fails on the stub IDAT, not the limit).
        with self.assertRaises(mix_photos.PhotoStoreError) as ctx:
            mix_photos.validate_and_normalize_photo(_png_header_only(8_000, 5_000))
        self.assertNotIn("pixel limit", str(ctx.exception))

    def test_refuses_symlinks_and_path_traversal_ids(self) -> None:
        # Symlinked photos dir fails closed
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir(mode=0o700)
        sym_photos = self.state_dir / "photos"
        sym_photos.symlink_to(outside)
        self.assertEqual(mix_photos.list_photos(self.state_dir), [])
        with self.assertRaises((OSError, mix_photos.PhotoStoreError)):
            mix_photos.store_photo(self.state_dir, MINIMAL_PNG)
        sym_photos.unlink()

        # Valid photo stored, then test path traversal and symlinked photo file
        photo, _ = mix_photos.store_photo(self.state_dir, MINIMAL_PNG)
        for bad_id in ("../secret", "a/b", "not-hex!", "short", "a" * 33):
            self.assertIsNone(mix_photos.read_photo_bytes(self.state_dir, bad_id))
            with self.assertRaises(mix_photos.PhotoStoreError):
                mix_photos.delete_photo(self.state_dir, bad_id)

        secret = outside / "secret.png"
        secret.write_bytes(MINIMAL_PNG)
        fake_id = "0123456789abcdef01234567"
        (self.state_dir / "photos" / f"{fake_id}.png").symlink_to(secret)
        self.assertIsNone(mix_photos.read_photo_bytes(self.state_dir, fake_id))
        with self.assertRaises(mix_photos.PhotoStoreError):
            mix_photos.delete_photo(self.state_dir, fake_id)
        self.assertTrue(secret.is_file())

        # Valid delete works cleanly
        deleted, rem = mix_photos.delete_photo(self.state_dir, photo["id"])
        self.assertTrue(deleted)
        self.assertEqual(rem, 0)


class MixPhotosHttpTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="steer-photos-http-")
        self.addCleanup(self.tmp.cleanup)
        self.state_dir = Path(self.tmp.name) / "state"
        self.state_dir.mkdir(mode=0o700)
        os.chmod(self.state_dir, 0o700)
        self.token = "tok-" + ("a" * 24)
        self.app = deck_pwa.DeckApp(
            db_path=self.state_dir / "desk.db",
            token=self.token,
            dry_run_deliveries=True,
        )
        self.server = deck_pwa.ThreadingHTTPServer(("127.0.0.1", 0), deck_pwa.make_handler(self.app))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)

    def _stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.app.close()

    def _req(self, method: str, path: str, *, body: bytes | None = None, headers: dict[str, str] | None = None, auth: bool = True):
        hdrs = dict(headers or {})
        if auth:
            hdrs.setdefault("Authorization", f"Bearer {self.token}")
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=body, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, dict(resp.headers.items()), resp.read()
        except urllib.error.HTTPError as err:
            return err.code, dict(err.headers.items()), err.read()

    def test_authenticated_upload_serve_state_and_delete_roundtrip(self) -> None:
        # Unauthenticated GET /api/photos -> 401
        st, _, _ = self._req("GET", "/api/photos", auth=False)
        self.assertEqual(st, 401)

        # Upload via JSON base64 -> 201
        body = json.dumps({"filename": "sunset.png", "data_b64": base64.b64encode(MINIMAL_PNG).decode("ascii")}).encode("utf-8")
        st, _, raw = self._req("POST", "/api/photos", body=body, headers={"Content-Type": "application/json"})
        self.assertEqual(st, 201, raw)
        created = json.loads(raw)
        self.assertTrue(created["ok"])
        self.assertEqual(created["count"], 1)
        pid = created["photo"]["id"]

        # GET /api/photos/<id> requires auth and sets strict security headers
        st_unauth, _, _ = self._req("GET", f"/api/photos/{pid}", auth=False)
        self.assertEqual(st_unauth, 401)
        st_img, hdrs, img_bytes = self._req("GET", f"/api/photos/{pid}")
        self.assertEqual(st_img, 200)
        self.assertTrue(hdrs.get("Content-Type", "").startswith("image/"))
        self.assertEqual(hdrs.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(hdrs.get("Cache-Control"), "private, no-store")
        self.assertEqual(hdrs.get("Content-Disposition"), "inline")
        self.assertGreater(len(img_bytes), 0)

        # Upload via multipart/form-data -> 201
        boundary = "----SteerTestBoundary7MA4YWxkTrZu0gW"
        mp = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="photo"; filename="pic.png"\r\n'
            "Content-Type: image/png\r\n\r\n"
        ).encode("utf-8") + MINIMAL_PNG + f"\r\n--{boundary}--\r\n".encode("utf-8")
        st_mp, _, raw_mp = self._req(
            "POST", "/api/photos", body=mp, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}
        )
        self.assertEqual(st_mp, 201, raw_mp)
        pid2 = json.loads(raw_mp)["photo"]["id"]

        # Included in GET /api/state
        st_state, _, raw_state = self._req("GET", "/api/state")
        self.assertEqual(st_state, 200)
        state_photos = json.loads(raw_state)["mix_photos"]
        self.assertEqual({p["id"] for p in state_photos}, {pid, pid2})

        # SVG upload rejected -> 400
        svg_body = json.dumps({
            "filename": "xss.svg",
            "data_b64": base64.b64encode(b"<svg><script>alert(1)</script></svg>").decode("ascii"),
        }).encode("utf-8")
        st_svg, _, _ = self._req("POST", "/api/photos", body=svg_body, headers={"Content-Type": "application/json"})
        self.assertEqual(st_svg, 400)

        # Pillow missing -> 503 JSON error, nothing stored
        with mock.patch.object(mix_photos, "_HAS_PIL", False):
            st_np, hdrs_np, raw_np = self._req("POST", "/api/photos", body=body, headers={"Content-Type": "application/json"})
        self.assertEqual(st_np, 503, raw_np)
        self.assertTrue(hdrs_np.get("Content-Type", "").startswith("application/json"))
        self.assertIn("require Pillow", json.loads(raw_np)["error"])
        self.assertEqual(len(mix_photos.list_photos(self.state_dir)), 2)

        # DELETE /api/photos/<id> removes photo cleanly
        st_del, _, raw_del = self._req("DELETE", f"/api/photos/{pid}")
        self.assertEqual(st_del, 200, raw_del)
        self.assertEqual(json.loads(raw_del)["count"], 1)
        st_gone, _, _ = self._req("GET", f"/api/photos/{pid}")
        self.assertEqual(st_gone, 404)


if __name__ == "__main__":
    unittest.main()
