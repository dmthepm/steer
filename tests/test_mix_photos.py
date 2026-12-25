#!/usr/bin/env python3
"""Unit & HTTP tests for local Empty-Deck Mix photo storage and /api/photos endpoints."""

from __future__ import annotations

import base64
import contextlib
import io
import json
import os
import sqlite3
import stat
import subprocess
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
import demo_mode
import media_preview
import mix_photos
import reading_images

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
        self.state_dir = Path(self.tmp.name).resolve() / "state"
        self.state_dir.mkdir(mode=0o700)
        os.chmod(self.state_dir, 0o700)

    @unittest.skipUnless(mix_photos._HAS_PIL, "Pillow absent")
    def test_demo_seeds_photos_under_a_symlinked_temp_root(self) -> None:
        alias = self.state_dir.parent / "tmp-alias"
        alias.symlink_to(self.state_dir, target_is_directory=True)

        def start(**kwargs):
            app = deck_pwa.DeckApp(db_path=kwargs["db_path"], demo_mode=True, config=kwargs["config"])
            self.assertTrue(app.list_mix_photos())
            return mock.Mock(deck_app=app)

        with mock.patch.object(tempfile, "tempdir", str(alias)), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(demo_mode.run_demo_cli(start, "127.0.0.1", 8788), 0)

    def test_heif_fails_closed_without_pillow_or_decoder(self) -> None:
        raw = b"\0\0\0\x10ftypheic\0\0\0\0"
        with mock.patch.object(mix_photos, "_HAS_PIL", False), \
                mock.patch.object(mix_photos, "_convert_heif") as convert:
            with self.assertRaises(mix_photos.PhotoUnavailableError):
                mix_photos.store_photo(self.state_dir, raw)
            convert.assert_not_called()
        with mock.patch.object(mix_photos, "_trusted_magick", return_value=None):
            with self.assertRaisesRegex(mix_photos.PhotoStoreError, "requires trusted ImageMagick"):
                mix_photos.store_photo(self.state_dir, raw)
        self.assertFalse((self.state_dir / "photos").exists())

    def test_binary_upload_extraction_keeps_request_limit(self) -> None:
        self.assertEqual(mix_photos.extract_upload_bytes("application/octet-stream", MINIMAL_PNG), MINIMAL_PNG)
        with self.assertRaises(mix_photos.PhotoStoreError):
            mix_photos.extract_upload_bytes("application/octet-stream", b"x" * (mix_photos.MAX_REQUEST_BYTES + 1))

    def test_heif_magic_requires_bounded_box_and_known_brand(self) -> None:
        for brand in mix_photos.HEIF_BRANDS:
            self.assertEqual(mix_photos._detect_magic_format(b"\0\0\0\x10ftyp" + brand + b"\0" * 4), "heif")
        self.assertEqual(mix_photos._detect_magic_format(b"\0\0\0\x14ftypzzzz\0\0\0\0avif"), "heif")
        for blob in (b"ftypheic", b"\0\0\0\x08ftypheic", b"\0\0\x20\0ftypheic",
                     b"\0\0\0\x10ftypzzzz\0\0\0\0"):
            self.assertIsNone(mix_photos._detect_magic_format(blob))

    @unittest.skipUnless(mix_photos._trusted_magick(), "magick absent")
    def test_real_avif_end_to_end_and_fake_heif_rejected(self) -> None:
        source = Path(self.tmp.name) / "source.jpg"
        source.write_bytes(_jpeg_with_exif(2400, 1200))
        encoded = Path(self.tmp.name) / "source.avif"
        subprocess.run([mix_photos._trusted_magick(), str(source), f"avif:{encoded}"], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=12)
        photo, count = mix_photos.store_photo(self.state_dir, encoded.read_bytes())
        self.assertEqual(count, 1)
        data, ctype = mix_photos.read_photo_bytes(self.state_dir, photo["id"])
        self.assertEqual(ctype, "image/jpeg")
        self.assertEqual(stat.S_IMODE((self.state_dir / "photos" / (photo["id"] + ".jpg")).stat().st_mode), 0o600)
        with mix_photos.Image.open(io.BytesIO(data)) as image:
            self.assertEqual(image.size, (1600, 800))
            self.assertFalse(image.getexif())
            self.assertFalse(image.info.get("icc_profile"))
        self.assertNotIn(b"SecretCamera", data)
        mix_photos.delete_photo(self.state_dir, photo["id"])
        for payload in (b"<svg><script/></svg>", b"garbage"):
            with self.assertRaises(mix_photos.PhotoStoreError):
                mix_photos.store_photo(self.state_dir, b"\0\0\0\x10ftypheic\0\0\0\0" + payload)
        self.assertEqual(mix_photos.list_photos(self.state_dir), [])
        self.assertEqual(list((self.state_dir / "photos").glob("*.jpg")), [])

    @unittest.skipUnless(mix_photos._trusted_magick(), "trusted magick absent")
    def test_magick_ignores_malicious_path_executable(self) -> None:
        trusted = mix_photos._trusted_magick()
        malicious = Path(self.tmp.name) / "magick"
        malicious.write_text("#!/bin/sh\nexit 99\n")
        malicious.chmod(0o755)
        commands = []

        def run(command, **options):
            commands.append(command)
            self.assertEqual(command[0], trusted)
            if "-ping" in command:
                return subprocess.CompletedProcess(command, 0, stdout=b"2 2")
            directory = Path(options["env"]["MAGICK_TEMPORARY_PATH"])
            (directory / "output.png").write_bytes(MINIMAL_PNG)
            return subprocess.CompletedProcess(command, 0)

        with mock.patch.dict(os.environ, {"PATH": self.tmp.name + os.pathsep + os.environ.get("PATH", "")}), \
                mock.patch.object(mix_photos.subprocess, "run", side_effect=run):
            mix_photos.validate_and_normalize_photo(b"\0\0\0\x10ftypheic\0\0\0\0")
        self.assertEqual(len(commands), 2)

    def test_magick_rejects_untrusted_system_targets(self) -> None:
        for mode, uid, executable in ((stat.S_IFREG | 0o777, 0, True),
                                      (stat.S_IFREG | 0o755, 1000, True),
                                      (stat.S_IFDIR | 0o755, 0, True),
                                      (stat.S_IFREG | 0o644, 0, False)):
            with self.subTest(mode=mode, uid=uid, executable=executable), \
                    mock.patch.object(mix_photos.os.path, "realpath", return_value="/usr/bin/magick"), \
                    mock.patch.object(mix_photos.os, "open", side_effect=[10, 11, 12, 13]), \
                    mock.patch.object(mix_photos.os, "close"), \
                    mock.patch.object(mix_photos.os, "fstat", side_effect=[
                        mock.Mock(st_mode=stat.S_IFDIR | 0o755, st_uid=0)] * 3 + [
                        mock.Mock(st_mode=mode, st_uid=uid)]):
                self.assertIsNone(mix_photos._trusted_magick())

    def test_magick_requires_trusted_ancestors(self) -> None:
        trusted = mock.Mock(st_mode=stat.S_IFDIR | 0o755, st_uid=0)
        for ancestor in range(3):
            for mode, uid in ((0o775, 0), (0o757, 0), (0o755, 1000)):
                infos = [trusted] * ancestor + [
                    mock.Mock(st_mode=stat.S_IFDIR | mode, st_uid=uid)]
                with self.subTest(ancestor=ancestor, mode=mode, uid=uid), \
                        mock.patch.object(mix_photos.os.path, "realpath", return_value="/usr/bin/magick"), \
                        mock.patch.object(mix_photos.os, "open", side_effect=[10, 11, 12, 13]), \
                        mock.patch.object(mix_photos.os, "close") as close, \
                        mock.patch.object(mix_photos.os, "fstat", side_effect=infos):
                    self.assertIsNone(mix_photos._trusted_magick())
                    self.assertEqual(close.call_count, ancestor + 1)

    def test_magick_traverses_resolved_path_without_following_links(self) -> None:
        trusted = mock.Mock(st_mode=stat.S_IFDIR | 0o755, st_uid=0)
        executable = mock.Mock(st_mode=stat.S_IFREG | 0o755, st_uid=0)
        with mock.patch.object(mix_photos.os.path, "realpath", return_value="/usr/bin/magick") as resolve, \
                mock.patch.object(mix_photos.os, "open", side_effect=[10, 11, 12, 13]) as open_fd, \
                mock.patch.object(mix_photos.os, "close") as close, \
                mock.patch.object(mix_photos.os, "fstat", side_effect=[trusted] * 3 + [executable]):
            self.assertEqual(mix_photos._trusted_magick(), "/usr/bin/magick")
        resolve.assert_called_once_with("/usr/bin/magick", strict=True)
        directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        self.assertEqual(open_fd.call_args_list, [
            mock.call("/", directory_flags),
            mock.call("usr", directory_flags, dir_fd=10),
            mock.call("bin", directory_flags, dir_fd=11),
            mock.call("magick", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=12),
        ])
        self.assertEqual(close.call_args_list, [mock.call(fd) for fd in (10, 11, 12, 13)])

    def test_magick_contract_and_cleanup(self) -> None:
        png = MINIMAL_PNG
        directories = []
        def run(command, **options):
            directory = Path(options["env"]["MAGICK_TEMPORARY_PATH"])
            directories.append(directory)
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((directory / "input").stat().st_mode), 0o600)
            self.assertFalse(options["shell"])
            self.assertEqual(options["timeout"], 12)
            self.assertEqual(options["env"], {"PATH": "/usr/bin:/bin", "MAGICK_TEMPORARY_PATH": str(directory)})
            for name, value in (("area", "40MP"), ("disk", "0"), ("time", "10"),
                                ("memory", "128MiB"), ("map", "256MiB"), ("thread", "1"),
                                ("width", "10000"), ("height", "10000")):
                self.assertIn(["-limit", name, value], [command[i:i+3] for i in range(len(command)-2)])
            self.assertIn(f"heic:{directory / 'input'}[0]", command)
            if "-ping" in command:
                return subprocess.CompletedProcess(command, 0, stdout=b"480 320")
            self.assertEqual(command[-3:], ["-auto-orient", "-strip", f"png:{directory / 'output.png'}"])
            (directory / "output.png").write_bytes(png)
            return subprocess.CompletedProcess(command, 0)
        with mock.patch.object(mix_photos, "_trusted_magick", return_value="/usr/bin/magick"), \
                mock.patch.object(mix_photos.subprocess, "run", side_effect=run):
            mix_photos.validate_and_normalize_photo(b"\0\0\0\x10ftypheic\0\0\0\0")
        self.assertTrue(directories)
        self.assertTrue(all(not directory.exists() for directory in directories))

    def test_magick_rejects_unsafe_and_oversized_output(self) -> None:
        for kind in ("symlink", "oversize", "fifo", "pixel-bomb"):
            directories = []
            def run(command, **options):
                directory = Path(options["env"]["MAGICK_TEMPORARY_PATH"])
                directories.append(directory)
                if "-ping" in command:
                    return subprocess.CompletedProcess(command, 0, stdout=b"64 48")
                target = directory / "output.png"
                if kind == "symlink":
                    target.symlink_to(directory / "input")
                elif kind == "oversize":
                    with target.open("wb") as stream:
                        stream.truncate(mix_photos.MAX_CONVERTED_BYTES + 1)
                elif kind == "fifo":
                    os.mkfifo(target)
                else:
                    target.write_bytes(_png_header_only(10000, 4001))
                return subprocess.CompletedProcess(command, 0)
            with mock.patch.object(mix_photos, "_trusted_magick", return_value="/usr/bin/magick"), \
                    mock.patch.object(mix_photos.subprocess, "run", side_effect=run):
                with self.assertRaises(mix_photos.PhotoStoreError):
                    mix_photos.store_photo(self.state_dir, b"\0\0\0\x10ftypheic\0\0\0\0")
            self.assertTrue(all(not directory.exists() for directory in directories))
            self.assertFalse((self.state_dir / "photos").exists())

    def test_heif_pixel_limit_and_timeout_cleanup(self) -> None:
        for failure in (subprocess.CompletedProcess([], 0, stdout=b"10000 4001"),
                        subprocess.TimeoutExpired("magick", 12)):
            directories = []
            def run(command, **options):
                directories.append(Path(options["env"]["MAGICK_TEMPORARY_PATH"]))
                if isinstance(failure, Exception):
                    raise failure
                return failure
            with mock.patch.object(mix_photos, "_trusted_magick", return_value="/usr/bin/magick"), \
                    mock.patch.object(mix_photos.subprocess, "run", side_effect=run) as process:
                with self.assertRaises(mix_photos.PhotoStoreError):
                    mix_photos.store_photo(self.state_dir, b"\0\0\0\x10ftypheic\0\0\0\0")
            self.assertEqual(process.call_count, 1)
            self.assertTrue(all(not directory.exists() for directory in directories))
            self.assertFalse((self.state_dir / "photos").exists())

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

    @unittest.skipUnless(mix_photos._HAS_PIL, "Pillow absent")
    def test_accepts_gif_bmp_tiff_and_extended_heif_brands(self) -> None:
        from PIL import Image
        for fmt in ("GIF", "BMP", "TIFF"):
            buf = io.BytesIO()
            Image.new("RGB", (8, 6), (20, 40, 80)).save(buf, format=fmt)
            encoded, ext, w, h = mix_photos.validate_and_normalize_photo(buf.getvalue())
            self.assertIn(ext, ("jpg", "png"))
            self.assertEqual((w, h), (8, 6))
            self.assertGreater(len(encoded), 0)
        # 12-byte ftyp, extended HEIF brand, and 64-bit extended-size ftyp box
        self.assertEqual(mix_photos._detect_magic_format(b"\x00\x00\x00\x0cftypheic"), "heif")
        self.assertEqual(mix_photos._detect_magic_format(b"\x00\x00\x00\x14ftypisom\x00\x00\x00\x00miaf"), "heif")
        ftyp64 = b"\x00\x00\x00\x01ftyp" + (28).to_bytes(8, "big") + b"isom\x00\x00\x00\x00heif"
        self.assertEqual(mix_photos._detect_magic_format(ftyp64), "heif")
        # Rejected uploads log fixed category and byte length only, never payload bytes.
        secret_payload = b"SECRET_TOKEN_XYZ_1234567890"
        stderr_buf = io.StringIO()
        with mock.patch.object(mix_photos.sys, "stderr", stderr_buf), self.assertRaises(mix_photos.PhotoStoreError):
            mix_photos.validate_and_normalize_photo(secret_payload)
        logged = stderr_buf.getvalue()
        self.assertIn("category=unsupported_magic", logged)
        self.assertIn(f"bytes={len(secret_payload)}", logged)
        self.assertNotIn("SECRET", logged)
        self.assertNotIn(secret_payload[:8].hex(), logged)


class MixPhotosHttpTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="steer-photos-http-")
        self.addCleanup(self.tmp.cleanup)
        self.state_dir = Path(self.tmp.name).resolve() / "state"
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

    @unittest.skipUnless(mix_photos._HAS_PIL, "Pillow absent")
    def test_reading_images_route_serves_only_owned_raster_by_content_id(self) -> None:
        with io.BytesIO() as output:
            mix_photos.Image.new("RGBA", (120, 100), (12, 50, 90, 210)).save(output, "PNG")
            image = reading_images.save_image(self.state_dir, output.getvalue())
        url = f"/api/reading-images/{image['id']}"
        status, headers, body = self._req("GET", url)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "image/png")
        # Authenticated figures must not stay readable from the browser cache after logout or revocation.
        self.assertEqual(headers["Cache-Control"], "private, no-store")
        self.assertEqual(headers["Content-Disposition"], "inline")
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertTrue(body.startswith(b"\x89PNG"))
        self.assertEqual(self._req("GET", "/api/reading-images/invalid")[0], 400)
        self.assertEqual(self._req("GET", "/api/reading-images/" + "f" * 24)[0], 404)
        stored = self.state_dir / "reading_images" / f"{image['id']}.png"
        stored.rename(stored.with_suffix(".original"))
        stored.symlink_to(stored.with_suffix(".original"))
        self.assertEqual(self._req("GET", url)[0], 404)
        img_src = next(part.strip() for part in deck_pwa.APP_CSP.split(";") if part.strip().startswith("img-src"))
        self.assertEqual(img_src, "img-src 'self' data: blob:")

    @unittest.skipUnless(mix_photos._HAS_PIL, "Pillow absent")
    def test_conversion_does_not_hold_app_lock(self) -> None:
        started = threading.Event()
        release = threading.Event()
        responses = []

        def convert(blob):
            started.set()
            if not release.wait(3):
                raise RuntimeError("test conversion was not released")
            return MINIMAL_PNG

        def upload():
            responses.append(self._req("POST", "/api/photos",
                body=b"\0\0\0\x10ftypheic\0\0\0\0",
                headers={"Content-Type": "application/octet-stream"}))

        with mock.patch.object(mix_photos, "_convert_heif", side_effect=convert):
            worker = threading.Thread(target=upload)
            worker.start()
            try:
                self.assertTrue(started.wait(2))
                acquired = self.app.lock.acquire(timeout=0.5)
                if acquired:
                    self.app.lock.release()
                self.assertTrue(acquired, "conversion held the global app lock")
            finally:
                release.set()
                worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(responses[0][0], 201)

    def test_busy_preparation_returns_503_without_decoding(self) -> None:
        semaphore = threading.BoundedSemaphore(2)
        with mock.patch.object(mix_photos, "_CONVERT_SEM", semaphore), \
                mock.patch.object(mix_photos, "validate_and_normalize_photo") as decode:
            self.assertTrue(semaphore.acquire(blocking=False))
            self.assertTrue(semaphore.acquire(blocking=False))
            try:
                status, _, body = self._req("POST", "/api/photos", body=MINIMAL_PNG,
                    headers={"Content-Type": "application/octet-stream"})
                self.assertEqual(status, 503)
                self.assertEqual(json.loads(body)["error"], "photo upload busy; retry in a moment")
                decode.assert_not_called()
            finally:
                semaphore.release()
                semaphore.release()
        self.assertEqual(mix_photos.list_photos(self.state_dir), [])

    @unittest.skipUnless(mix_photos._trusted_magick(), "magick absent")
    def test_real_avif_binary_http_roundtrip(self) -> None:
        encoded = Path(self.tmp.name) / "photo.avif"
        subprocess.run([mix_photos._trusted_magick(), "-size", "64x48", "xc:navy", f"avif:{encoded}"],
                       check=True, timeout=12, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        status, _, body = self._req("POST", "/api/photos", body=encoded.read_bytes(),
                                    headers={"Content-Type": "application/octet-stream"})
        self.assertEqual(status, 201, body)
        photo = json.loads(body)["photo"]
        status, headers, data = self._req("GET", photo["url"])
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "image/jpeg")
        with mix_photos.Image.open(io.BytesIO(data)) as image:
            self.assertEqual(image.size, (64, 48))
            self.assertFalse(image.getexif())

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

    def _store_large_photo(self) -> tuple[str, bytes]:
        noise = mix_photos.Image.effect_noise((1600, 1200), 60).convert("RGB")
        with io.BytesIO() as out:
            noise.save(out, "JPEG", quality=92)
            photo, _ = mix_photos.store_photo(self.state_dir, out.getvalue())
        stored = (self.state_dir / "photos" / f"{photo['id']}.jpg").read_bytes()
        self.assertGreater(len(stored), media_preview.MIN_SOURCE_BYTES)
        return photo["id"], stored

    @unittest.skipUnless(media_preview.HAS_WEBP, "Pillow with WebP absent")
    def test_photo_preview_is_a_small_private_webp_and_the_plain_url_stays_full(self) -> None:
        pid, stored = self._store_large_photo()
        status, headers, body = self._req("GET", f"/api/photos/{pid}?v=preview")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "image/webp")
        self.assertEqual(headers["X-Steer-Media-Variant"], "preview")
        self.assertEqual(headers["Cache-Control"], "private, no-store")
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(int(headers["Content-Length"]), len(body))
        self.assertLess(len(body), len(stored) / 2)
        with mix_photos.Image.open(io.BytesIO(body)) as im:
            self.assertEqual((im.format, im.size), ("WEBP", (780, 585)))
        for query in ("", "?v=evil", "?v=preview&v=preview"):
            status, headers, body = self._req("GET", f"/api/photos/{pid}{query}")
            self.assertEqual((status, headers["X-Steer-Media-Variant"], body), (200, "original", stored), query)
        self.assertEqual(self._req("GET", f"/api/photos/{pid}?v=preview", auth=False)[0], 401)
        self.assertEqual(self._req("GET", f"/api/photos/{'f' * 24}?v=preview")[0], 404)

    @unittest.skipUnless(mix_photos._HAS_PIL, "Pillow absent")
    def test_photo_preview_falls_back_to_the_stored_photo(self) -> None:
        pid, stored = self._store_large_photo()
        with mock.patch.object(media_preview, "HAS_WEBP", False):
            status, headers, body = self._req("GET", f"/api/photos/{pid}?v=preview")
        self.assertEqual((status, headers["Content-Type"], body), (200, "image/jpeg", stored))
        self.assertEqual(headers["X-Steer-Media-Variant"], "original")

    @unittest.skipUnless(media_preview.HAS_WEBP, "Pillow with WebP absent")
    def test_deleting_a_photo_leaves_no_preview_of_it_on_disk(self) -> None:
        cache = self.state_dir / media_preview.CACHE_DIRNAME
        pid, _ = self._store_large_photo()
        self._req("GET", f"/api/photos/{pid}?v=preview")
        self.assertEqual(len(list(cache.iterdir())), 1)
        self.assertEqual(self._req("DELETE", f"/api/photos/{pid}")[0], 200)
        self.assertEqual(list(cache.iterdir()), [])

        # Deleted while its preview is being made: the request still leaves nothing behind.
        pid, _ = self._store_large_photo()
        encode = media_preview._encode

        def delete_midway(fd: int, size: int):
            data = encode(fd, size)
            mix_photos.delete_photo(self.state_dir, pid)
            return data

        with mock.patch.object(media_preview, "_encode", side_effect=delete_midway):
            self.assertEqual(self._req("GET", f"/api/photos/{pid}?v=preview")[0], 404)
        self.assertEqual(list(cache.iterdir()), [])

    def test_photo_vote_hides_everywhere_undo_clears_and_unknown_ids_are_refused(self) -> None:
        def upload(name: str) -> str:
            body = json.dumps({"filename": name, "data_b64": base64.b64encode(MINIMAL_PNG).decode("ascii")}).encode("utf-8")
            st, _, raw = self._req("POST", "/api/photos", body=body, headers={"Content-Type": "application/json"})
            self.assertEqual(st, 201, raw)
            return json.loads(raw)["photo"]["id"]

        def vote(payload: dict) -> tuple[int, dict]:
            st, _, raw = self._req(
                "POST", "/api/feed-vote", body=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}
            )
            return st, json.loads(raw)

        def hidden_flags(path: str = "/api/state") -> dict:
            st, _, raw = self._req("GET", path)
            self.assertEqual(st, 200)
            data = json.loads(raw)
            return {p["id"]: p["hidden"] for p in data["mix_photos" if path == "/api/state" else "photos"]}

        pid, keep = upload("a.png"), upload("b.png")
        self.assertEqual(hidden_flags(), {pid: False, keep: False})

        st, res = vote({"item_id": pid, "kind": "photo", "vote": "down"})
        self.assertEqual(st, 200, res)
        self.assertEqual(res, {"ok": True, "item_id": pid, "kind": "photo", "vote": "down", "hidden": True})
        # Every device reads the flag from its next poll; the file itself stays in the library.
        self.assertEqual(hidden_flags(), {pid: True, keep: False})
        self.assertEqual(hidden_flags("/api/photos"), {pid: True, keep: False})
        self.assertEqual(self._req("GET", f"/api/photos/{pid}")[0], 200)

        st, res = vote({"item_id": pid, "kind": "photo", "vote": "clear"})
        self.assertEqual((st, res["hidden"]), (200, False))
        self.assertEqual(hidden_flags(), {pid: False, keep: False})

        for bad in (
            {"item_id": "f" * 24, "kind": "photo", "vote": "down"},          # no such photo
            {"item_id": "story-alpha", "kind": "photo", "vote": "down"},     # not a photo id
            {"item_id": pid, "kind": "photo", "vote": "up"},                 # photos take no upvote
            {"item_id": pid, "kind": "photo", "vote": "seen"},
            {"item_id": pid, "kind": "photo", "vote": "down", "reason": "topic"},
            {"item_id": pid, "kind": "photo", "vote": "down", "note": "too dark"},
            {"item_id": pid, "kind": "news", "vote": "down"},                # photos are not reading items
        ):
            st, res = vote(bad)
            self.assertEqual(st, 400, (bad, res))
        self.assertEqual(self._req("DELETE", f"/api/photos/{keep}")[0], 200)
        self.assertEqual(vote({"item_id": keep, "kind": "photo", "vote": "down"})[0], 400)

        with contextlib.closing(sqlite3.connect(self.state_dir / "desk.db")) as db:
            self.assertEqual(
                db.execute("SELECT item_id, kind, vote, note, reason, mute_key FROM feed_votes ORDER BY id").fetchall(),
                [(pid, "photo", "down", "", "", ""), (pid, "photo", "clear", "", "", "")],
            )

    def test_unreadable_photo_votes_never_return_a_hidden_photo_to_rotation(self) -> None:
        photo, _ = mix_photos.store_photo(self.state_dir, mix_photos.make_demo_photo_bytes())
        pid = photo["id"]
        self.app.feed_vote({"item_id": pid, "kind": "photo", "vote": "down"})
        self.assertEqual([p["hidden"] for p in self.app.list_mix_photos()], [True])

        real_open = self.app._open

        def open_denying_votes(*args, **kwargs):
            d = real_open(*args, **kwargs)
            d.conn.set_authorizer(
                lambda action, table, *_: sqlite3.SQLITE_DENY
                if action == sqlite3.SQLITE_READ and table == "feed_votes" else sqlite3.SQLITE_OK
            )
            return d

        with mock.patch.object(self.app, "_open", side_effect=open_denying_votes):
            self.assertEqual([p["hidden"] for p in self.app.list_mix_photos()], [None])
            self.assertEqual([p["hidden"] for p in self.app.get_state()["mix_photos"]], [None])
            st, _, raw = self._req("GET", "/api/photos")
            self.assertEqual((st, [p["hidden"] for p in json.loads(raw)["photos"]]), (200, [None]))
        with mock.patch.object(self.app, "_open", side_effect=sqlite3.OperationalError("database is locked")):
            self.assertEqual([p["hidden"] for p in self.app.list_mix_photos()], [None])
        self.assertEqual([p["hidden"] for p in self.app.list_mix_photos()], [True])

    def test_mpo_iphone_jpeg_accepted_and_reencoded_to_clean_jpg(self):
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (32, 24), (120, 180, 220)).save(buf, format="JPEG")
        jpg = buf.getvalue()
        real_open = mix_photos._open_image

        def open_as_mpo(blob):
            img = real_open(blob)
            img.format = "MPO"
            return img

        with mock.patch.object(mix_photos, "_open_image", side_effect=open_as_mpo):
            encoded, ext, w, h = mix_photos.validate_and_normalize_photo(jpg)
        self.assertEqual(ext, "jpg")
        self.assertEqual((w, h), (32, 24))
        self.assertTrue(encoded.startswith(b"\xff\xd8\xff"))


if __name__ == "__main__":
    unittest.main()
