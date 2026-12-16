#!/usr/bin/env python3
"""Tests for playable video attachments (.mp4/.mov/.webm/.m4v) across validate, CLI, inbox_sync, and PWA Range/HEAD."""
from __future__ import annotations

import base64
import hashlib
import http.client
import io
import json
import os
import socket
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import deck_pwa
import deck_views
import desk_d
import inbox_sync
import steer_cli
import steer_validate

PNG_BYTES = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x40\x00\x00\x00\x40\x08\x02\x00\x00\x00\x25\x0b\xe6\x89"
MP4_BYTES = (20).to_bytes(4, "big") + b"ftypisom\x00\x00\x02\x00isom" + b"\x00\x00\x00\x08free"
M4V_BYTES = (20).to_bytes(4, "big") + b"ftypM4V \x00\x00\x00\x00M4V " + b"\x00\x00\x00\x08free"
MOV_BYTES = (20).to_bytes(4, "big") + b"ftypqt  \x00\x00\x02\x00qt  " + b"\x00\x00\x00\x08free"
MOV_LEGACY = (16).to_bytes(4, "big") + b"moov" + b"\x00" * 8
WEBM_BYTES = b"\x1a\x45\xdf\xa3\x9f\x42\x86\x81\x01\x42\xf7\x81\x01"
SVG_BYTES = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 390 120"><rect width="390" height="120" fill="#111"/><text x="16" y="40" font-size="16" fill="#fff">Status</text></svg>'


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _make_drop(inbox_dir: Path, drop_id: str, card_obj: dict) -> None:
    drop_dir = inbox_dir / f"{drop_id}.d"
    drop_dir.mkdir(exist_ok=True)
    card_bytes = json.dumps(card_obj).encode("utf-8")
    card_file = drop_dir / "steer-card-vid.json"
    card_file.write_bytes(card_bytes)
    env_obj = {
        "id": drop_id,
        "business": "product",
        "from": "product-orchestrator",
        "text": "desk-card",
        "file": {
            "path": str(card_file),
            "size": len(card_bytes),
            "sha256": hashlib.sha256(card_bytes).hexdigest(),
        },
    }
    (inbox_dir / f"{drop_id}.json").write_text(json.dumps(env_obj), encoding="utf-8")


class VideoValidateTests(unittest.TestCase):
    def test_video_magic_accepts_valid_containers(self) -> None:
        self.assertIsNone(steer_validate.video_magic_problem(MP4_BYTES, "video/mp4"))
        self.assertIsNone(steer_validate.video_magic_problem(M4V_BYTES, "video/x-m4v"))
        self.assertIsNone(steer_validate.video_magic_problem(MOV_BYTES, "video/quicktime"))
        self.assertIsNone(steer_validate.video_magic_problem(MOV_LEGACY, "video/quicktime"))
        self.assertIsNone(steer_validate.video_magic_problem(WEBM_BYTES, "video/webm"))

    def test_video_magic_refuses_mismatches_and_bad_boxes(self) -> None:
        self.assertIsNotNone(steer_validate.video_magic_problem(PNG_BYTES, "video/mp4"))
        self.assertIsNotNone(steer_validate.video_magic_problem(b"<html>bad</html>", "video/mp4"))
        self.assertIsNotNone(steer_validate.video_magic_problem(MP4_BYTES, "video/webm"))
        self.assertIsNotNone(steer_validate.video_magic_problem(WEBM_BYTES, "video/mp4"))
        bad_box = (9999).to_bytes(4, "big") + b"ftypisom\x00\x00\x00\x00"
        self.assertIsNotNone(steer_validate.video_magic_problem(bad_box, "video/mp4"))
        bad_brand = (16).to_bytes(4, "big") + b"ftyp\x00\xff\x01\x02\x00\x00\x00\x00"
        self.assertIsNotNone(steer_validate.video_magic_problem(bad_brand, "video/mp4"))
        self.assertIsNotNone(steer_validate.video_magic_problem(MP4_BYTES, "video/x-msvideo"))

    def test_decode_inline_video_and_bounds(self) -> None:
        ext, raw = steer_validate.decode_inline_video({"video_b64": _b64(MP4_BYTES), "video_mime": "video/mp4"})
        self.assertEqual((ext, raw), (".mp4", MP4_BYTES))
        self.assertIsNone(steer_validate.decode_inline_video({}))
        for bad in (
            {"video_b64": _b64(MP4_BYTES)},
            {"video_mime": "video/mp4"},
            {"video_b64": "not!base64", "video_mime": "video/mp4"},
            {"video_b64": _b64(PNG_BYTES), "video_mime": "video/mp4"},
            {"video_b64": _b64(MP4_BYTES), "video_mime": "video/avi"},
        ):
            with self.assertRaises(ValueError):
                steer_validate.decode_inline_video(bad)
        oversize = "A" * (((steer_validate.MAX_INLINE_VIDEO_BYTES + 2) // 3) * 4 + 4)
        with mock.patch.object(steer_validate.base64, "b64decode", side_effect=AssertionError("decoded oversize")):
            with self.assertRaises(ValueError):
                steer_validate.decode_inline_video({"video_b64": oversize, "video_mime": "video/mp4"})

    def test_decode_inline_media_mixed_and_caps(self) -> None:
        res = steer_validate.decode_inline_media({
            "inline_media": [
                {"mime": "image/png", "data_b64": _b64(PNG_BYTES)},
                {"mime": "video/mp4", "data_b64": _b64(MP4_BYTES)},
                {"mime": "video/webm", "data_b64": _b64(WEBM_BYTES)},
            ]
        })
        self.assertEqual(res, [(".png", PNG_BYTES), (".mp4", MP4_BYTES), (".webm", WEBM_BYTES)])
        for bad in (
            [],
            "nope",
            [{"mime": "image/png", "data_b64": _b64(PNG_BYTES), "extra": 1}],
            [{"mime": "video/mp4", "data_b64": _b64(PNG_BYTES)}],
            [{"mime": "image/png", "data_b64": _b64(PNG_BYTES)}] * 5,
        ):
            with self.assertRaises(ValueError):
                steer_validate.decode_inline_media({"inline_media": bad})
        big_img = PNG_BYTES + b"\x00" * (2 * 1024 * 1024)
        big_vid = (20).to_bytes(4, "big") + b"ftypisom\x00\x00\x02\x00isom" + b"\x00" * (4 * 1024 * 1024)
        with self.assertRaises(ValueError):
            steer_validate.decode_all_inline_media({
                "image_b64": _b64(big_img),
                "image_mime": "image/png",
                "video_b64": _b64(big_vid),
                "video_mime": "video/mp4",
            })


class VideoCliTests(unittest.TestCase):
    def _run_cli(self, argv: list[str], *, caller_biz: str | None = None):
        stdout, stderr = io.StringIO(), io.StringIO()
        caller = f"{caller_biz}-agent" if caller_biz else steer_cli.OPERATOR_USERNAME
        with mock.patch.object(steer_cli, "resolve_caller_identity", return_value=(caller, caller_biz)), \
             mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr):
            rc = steer_cli.main(argv)
        return rc, stdout.getvalue(), stderr.getvalue()

    def test_business_gate_single_video_multi_media_and_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            png = p / "sheet.png"
            mp4 = p / "ad1.mp4"
            webm = p / "ad2.webm"
            svg1 = p / "a.svg"
            svg2 = p / "b.svg"
            bad = p / "fake.mp4"
            sym = p / "link.mp4"
            png.write_bytes(PNG_BYTES)
            mp4.write_bytes(MP4_BYTES)
            webm.write_bytes(WEBM_BYTES)
            svg1.write_bytes(SVG_BYTES)
            svg2.write_bytes(SVG_BYTES)
            bad.write_bytes(PNG_BYTES)
            os.symlink(mp4, sym)

            # Single PNG keeps legacy image_b64 + image_mime
            out_png = p / "card-png.json"
            rc, _, _ = self._run_cli(
                ["ask", "--subject", "Review visual", "--body", "Check the sheet.", "--context", "Sheet ready.",
                 "--opt", "A:Approve", "--opt", "B:Revise", "--attach", str(png), "--out", str(out_png), "--dry-run"],
                caller_biz="product",
            )
            self.assertEqual(rc, 0)
            card = json.loads(out_png.read_text(encoding="utf-8"))
            self.assertEqual(card["image_mime"], "image/png")
            self.assertIn("image_b64", card)
            self.assertNotIn("inline_media", card)

            # Single MP4 emits video_b64 + video_mime
            out_mp4 = p / "card-mp4.json"
            rc, _, _ = self._run_cli(
                ["ask", "--subject", "Review ad video", "--body", "Watch the new product ad clip.", "--context", "Clip ready.",
                 "--opt", "A:Ship it", "--opt", "B:Hold", "--attach", str(mp4), "--out", str(out_mp4), "--dry-run"],
                caller_biz="product",
            )
            self.assertEqual(rc, 0)
            card = json.loads(out_mp4.read_text(encoding="utf-8"))
            self.assertEqual(card["video_mime"], "video/mp4")
            self.assertEqual(base64.b64decode(card["video_b64"]), MP4_BYTES)

            # Mixed sheet + 2 videos emits inline_media (up to 4)
            out_mix = p / "card-mix.json"
            rc, _, _ = self._run_cli(
                ["ask", "--subject", "Review motion pack", "--body", "Static sheet plus two motion clips.", "--context", "Pack ready.",
                 "--opt", "A:Lock pack", "--opt", "B:Hold",
                 "--attach", str(png), "--attach", str(mp4), "--attach", str(webm), "--out", str(out_mix), "--dry-run"],
                caller_biz="product",
            )
            self.assertEqual(rc, 0)
            card = json.loads(out_mix.read_text(encoding="utf-8"))
            self.assertEqual([m["mime"] for m in card["inline_media"]], ["image/png", "video/mp4", "video/webm"])

            # Duplicate SVG diagrams are refused rather than silently dropping the second
            rc, _, err = self._run_cli(
                ["ask", "--subject", "Two diagrams", "--body", "Check both.", "--context", "Two SVGs.",
                 "--opt", "A:Ok", "--opt", "B:No",
                 "--attach", str(svg1), "--attach", str(svg2), "--dry-run"],
                caller_biz="product",
            )
            self.assertNotEqual(rc, 0)
            self.assertIn("at most one diagram_svg", err)

            # Combined diagram + video exceeding 8 MiB final encoded JSON is refused
            big_svg = p / "huge.svg"
            big_svg.write_bytes(
                b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 390 120"><text x="16" y="40" font-size="16">'
                + b"x" * (3 * 1024 * 1024)
                + b"</text></svg>"
            )
            med_mp4 = p / "five-mb.mp4"
            med_mp4.write_bytes(MP4_BYTES + b"\x00" * (5 * 1024 * 1024))
            rc, _, err = self._run_cli(
                ["ask", "--subject", "Too large combined", "--body", "Huge diagram plus big video.", "--context", "Over 8 MiB.",
                 "--opt", "A:Ok", "--opt", "B:No",
                 "--attach", str(big_svg), "--attach", str(med_mp4), "--dry-run"],
                caller_biz="product",
            )
            self.assertNotEqual(rc, 0)
            self.assertIn("business gate cap", err)

            # Bad magic and symlink refused
            for bad_path in (bad, sym):
                with self.assertRaises(steer_cli.SteerError):
                    steer_cli.prepare_attachment(bad_path)

            # 5 business attachments refused
            rc, _, err = self._run_cli(
                ["ask", "--subject", "Too many", "--body", "Five clips.", "--context", "Over cap.",
                 "--opt", "A:Ok", "--opt", "B:No",
                 "--attach", str(mp4), "--attach", str(mp4), "--attach", str(mp4),
                 "--attach", str(mp4), "--attach", str(mp4), "--dry-run"],
                caller_biz="product",
            )
            self.assertNotEqual(rc, 0)
            self.assertIn("at most 4", err)

    def test_local_6mb_video_refuses_export_but_sends_directly_to_local_db(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            vid6 = p / "clip6m.mp4"
            vid6.write_bytes(MP4_BYTES + b"\x00" * (6 * 1024 * 1024))
            out_json = p / "exported.json"

            # Exporting via --out --dry-run must refuse instead of silently dropping the 6 MiB video
            rc, _, err = self._run_cli(
                ["ask", "--subject", "Local clip", "--body", "Review local 6 MiB clip.", "--context", "Local render.",
                 "--opt", "A:Ship", "--opt", "B:Hold",
                 "--attach", str(vid6), "--out", str(out_json), "--dry-run"],
                caller_biz=None,
            )
            self.assertNotEqual(rc, 0)
            self.assertIn("cannot export attachments exceeding inline JSON cap", err)
            self.assertFalse(out_json.exists())

            # Sending directly to local desk passes the 6 MiB path straight through raw_media_paths
            seen: dict = {}

            def fake_local_send(card, *, owner, db_path, raw_media_paths=None):
                seen["raw_media_paths"] = list(raw_media_paths or [])
                return {"sent": True, "transport": "local-db", "result": {"code": "H1"}}

            with mock.patch.object(steer_cli, "send_via_local_desk", side_effect=fake_local_send):
                rc, _, err = self._run_cli(
                    ["ask", "--subject", "Local clip", "--body", "Review local 6 MiB clip.", "--context", "Local render.",
                     "--opt", "A:Ship", "--opt", "B:Hold",
                     "--attach", str(vid6), "--send"],
                    caller_biz=None,
                )
            self.assertEqual(rc, 0, err)
            self.assertEqual(seen["raw_media_paths"], [str(vid6.resolve())])

            # Local path-only --send still supports two SVGs in order, while --out/--dry-run refuses duplicate fields
            svg1 = p / "first.svg"
            svg2 = p / "second.svg"
            svg1.write_bytes(SVG_BYTES)
            svg2.write_bytes(SVG_BYTES)
            rc, _, err = self._run_cli(
                ["ask", "--subject", "Two local SVGs", "--body", "Compare both visuals.", "--context", "Both SVGs.",
                 "--opt", "A:First", "--opt", "B:Second",
                 "--attach", str(svg1), "--attach", str(svg2), "--dry-run"],
                caller_biz=None,
            )
            self.assertNotEqual(rc, 0)
            self.assertIn("at most one diagram_svg", err)

            seen.clear()
            with mock.patch.object(steer_cli, "send_via_local_desk", side_effect=fake_local_send):
                rc, _, err = self._run_cli(
                    ["ask", "--subject", "Two local SVGs", "--body", "Compare both visuals.", "--context", "Both SVGs.",
                     "--opt", "A:First", "--opt", "B:Second",
                     "--attach", str(svg1), "--attach", str(svg2), "--send"],
                    caller_biz=None,
                )
            self.assertEqual(rc, 0, err)
            self.assertEqual(seen["raw_media_paths"], [str(svg1.resolve()), str(svg2.resolve())])

    def test_provider_stamp_crossing_8mib_gate_cap_refuses_before_transport(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            # Craft a diagram + 5 MiB video so the pre-stamp card is right under 8 MiB and _stamp_provider pushes it over
            mp4 = p / "five.mp4"
            mp4.write_bytes(MP4_BYTES + b"\x00" * (5 * 1024 * 1024))
            svg = p / "pad.svg"
            base_prefix = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 390 120"><text x="16" y="40" font-size="16">'
            base_suffix = b"</text></svg>"
            svg.write_bytes(base_prefix + base_suffix)
            out_probe = p / "probe.json"
            rc, _, err = self._run_cli(
                ["ask", "--subject", "Boundary test", "--body", "Check gate size.", "--context", "Exact boundary.",
                 "--opt", "A:Yes", "--opt", "B:No",
                 "--attach", str(svg), "--attach", str(mp4), "--out", str(out_probe), "--dry-run"],
                caller_biz="product",
            )
            self.assertEqual(rc, 0, err)
            base_len = out_probe.stat().st_size
            # Pad so pre-stamp serialized JSON is exactly 8,388,608 bytes; adding provider pushes it over 8 MiB
            pad_len = steer_cli.MAX_GATE_CARD_JSON_BYTES - base_len
            self.assertGreater(pad_len, 0)
            svg.write_bytes(base_prefix + (b"x" * pad_len) + base_suffix)

            runner = mock.Mock()

            def fake_stamp(card):
                card["provider"] = "codex"
                card["model"] = "gpt-5.4"

            with mock.patch.object(steer_cli, "_stamp_provider", side_effect=fake_stamp), \
                 mock.patch.object(steer_cli.subprocess, "run", runner):
                rc, _, err = self._run_cli(
                    ["ask", "--subject", "Boundary test", "--body", "Check gate size.", "--context", "Exact boundary.",
                     "--opt", "A:Yes", "--opt", "B:No",
                     "--attach", str(svg), "--attach", str(mp4), "--send"],
                    caller_biz="product",
                )
            self.assertNotEqual(rc, 0)
            self.assertIn("business gate cap", err)
            runner.assert_not_called()


class VideoInboxAndPwaTests(unittest.TestCase):
    def test_inbox_ingests_inline_video_and_pwa_serves_range_head_and_rejects_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "desk.db"
            media_dir = root / "media"
            inbox_dir = root / "inbox"
            media_dir.mkdir()
            inbox_dir.mkdir()

            _make_drop(inbox_dir, "product-9001", {
                "kind": "question",
                "subject": "Motion video preview",
                "body": "Watch the H.264 clip and pick an option.",
                "context": "Motion ad rendered cleanly.",
                "options": [{"key": "A", "label": "Lock it"}, {"key": "B", "label": "Revise"}],
                "inline_media": [
                    {"mime": "video/mp4", "data_b64": _b64(MP4_BYTES)},
                    {"mime": "image/png", "data_b64": _b64(PNG_BYTES)},
                ],
            })

            daemon = desk_d.DeskDaemon(db_path=db_path)
            self.addCleanup(daemon.close)
            with mock.patch.object(inbox_sync, "DEFAULT_MEDIA_DIR", media_dir):
                created = inbox_sync.ingest_business_card_drops(daemon, inbox_dir=inbox_dir)

            self.assertEqual(len(created), 1)
            item_id = created[0]["id"]
            row = daemon.conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
            item_dict = deck_views.serialize_item(dict(row))
            stored_paths = json.loads(row["media_paths_json"])
            self.assertEqual(len(stored_paths), 2)
            self.assertEqual(
                item_dict["media_items"],
                [
                    {"url": f"/media/{item_id}/0", "type": "video", "name": Path(stored_paths[0]).name,
                     "bytes": len(MP4_BYTES)},
                    {"url": f"/media/{item_id}/1", "type": "image", "name": Path(stored_paths[1]).name,
                     "bytes": len(PNG_BYTES)},
                ],
            )

            token = "test-video-token-123456"
            app = deck_pwa.DeckApp(db_path=db_path, token=token, config={"app_name": "Steer", "owner_name": "Operator"})
            sock = socket.socket()
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            sock.close()
            server = deck_pwa.ThreadingHTTPServer(("127.0.0.1", port), deck_pwa.make_handler(app))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(server.shutdown)
            self.addCleanup(server.server_close)

            headers = {"Authorization": f"Bearer {token}"}

            # 1) Unauthenticated HEAD -> 401
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("HEAD", f"/media/{item_id}/0")
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(resp.status, 401)
            conn.close()

            # 2) Authenticated HEAD -> 200 with video/mp4, Accept-Ranges, Content-Length, empty body
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("HEAD", f"/media/{item_id}/0", headers=headers)
            resp = conn.getresponse()
            body = resp.read()
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.getheader("Content-Type"), "video/mp4")
            self.assertEqual(resp.getheader("Accept-Ranges"), "bytes")
            self.assertEqual(resp.getheader("Content-Length"), str(len(MP4_BYTES)))
            self.assertEqual(body, b"")
            conn.close()

            # 3) Authenticated HEAD on non-media route -> 405
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("HEAD", "/api/state", headers=headers)
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(resp.status, 405)
            conn.close()

            # 4) 2-byte Range probe -> 206 Partial Content
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", f"/media/{item_id}/0", headers={**headers, "Range": "bytes=0-1"})
            resp = conn.getresponse()
            body = resp.read()
            self.assertEqual(resp.status, 206)
            self.assertEqual(resp.getheader("Content-Range"), f"bytes 0-1/{len(MP4_BYTES)}")
            self.assertEqual(resp.getheader("Accept-Ranges"), "bytes")
            self.assertEqual(body, MP4_BYTES[:2])
            conn.close()

            # 5) Open-ended Range -> streamed 206 Partial Content
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", f"/media/{item_id}/0", headers={**headers, "Range": "bytes=4-"})
            resp = conn.getresponse()
            body = resp.read()
            self.assertEqual(resp.status, 206)
            self.assertEqual(resp.getheader("Content-Range"), f"bytes 4-{len(MP4_BYTES) - 1}/{len(MP4_BYTES)}")
            self.assertEqual(body, MP4_BYTES[4:])
            conn.close()

            # 6) Unsatisfiable Range -> 416
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", f"/media/{item_id}/0", headers={**headers, "Range": "bytes=9999-"})
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(resp.status, 416)
            self.assertEqual(resp.getheader("Content-Range"), f"bytes */{len(MP4_BYTES)}")
            conn.close()

            # 7) Full GET -> 200 exact bytes
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", f"/media/{item_id}/0", headers=headers)
            resp = conn.getresponse()
            body = resp.read()
            self.assertEqual(resp.status, 200)
            self.assertEqual(body, MP4_BYTES)
            conn.close()

            # 8) Replacement symlink at the stored media path is refused (404) on BOTH HEAD and GET
            video_path = Path(stored_paths[0])
            other = root / "other.mp4"
            other.write_bytes(MP4_BYTES)
            video_path.unlink()
            os.symlink(other, video_path)
            for method in ("HEAD", "GET"):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request(method, f"/media/{item_id}/0", headers=headers)
                resp = conn.getresponse()
                resp.read()
                self.assertEqual(resp.status, 404, f"{method} followed replacement symlink")
                conn.close()

    def test_failed_multi_file_write_and_db_error_clean_up_staged_media(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "desk.db"
            media_dir = root / "media"
            inbox_dir = root / "inbox"
            media_dir.mkdir()
            inbox_dir.mkdir()

            card_obj = {
                "kind": "question",
                "subject": "Cleanup check",
                "body": "Two inline attachments.",
                "context": "Should leave zero files on staging or DB failure.",
                "options": [{"key": "A", "label": "Yes"}, {"key": "B", "label": "No"}],
                "inline_media": [
                    {"mime": "video/mp4", "data_b64": _b64(MP4_BYTES)},
                    {"mime": "image/png", "data_b64": _b64(PNG_BYTES)},
                ],
            }
            _make_drop(inbox_dir, "product-9002", card_obj)

            daemon = desk_d.DeskDaemon(db_path=db_path)
            self.addCleanup(daemon.close)

            # 1) Second-file write failure cleans up the first written file and raises (retryable)
            real_write = inbox_sync._write_media_bytes_atomic
            calls = {"n": 0}

            def fail_second(base_dir, name, raw):
                calls["n"] += 1
                if calls["n"] == 2:
                    raise OSError("disk full")
                return real_write(base_dir, name, raw)

            with mock.patch.object(inbox_sync, "DEFAULT_MEDIA_DIR", media_dir), \
                 mock.patch.object(inbox_sync, "_write_media_bytes_atomic", side_effect=fail_second):
                with self.assertRaises(OSError):
                    inbox_sync.ingest_business_card_drops(daemon, inbox_dir=inbox_dir)
            self.assertEqual(list(media_dir.iterdir()), [], "first staged file left behind on second-file failure")

            # 2) Database error during create_item cleans up BOTH staged files and raises (retryable)
            with mock.patch.object(inbox_sync, "DEFAULT_MEDIA_DIR", media_dir), \
                 mock.patch.object(daemon, "create_item", side_effect=sqlite3.OperationalError("database is locked")):
                with self.assertRaises(sqlite3.OperationalError):
                    inbox_sync.ingest_business_card_drops(daemon, inbox_dir=inbox_dir)
            self.assertEqual(list(media_dir.iterdir()), [], "staged files left behind on SQLite error")

            # 3) Commit succeeds, then receipt write fails; a subsequent failing retry must NOT delete committed media
            with mock.patch.object(inbox_sync, "DEFAULT_MEDIA_DIR", media_dir), \
                 mock.patch.object(inbox_sync, "_mark_ingested", side_effect=sqlite3.OperationalError("receipt write failed")):
                with self.assertRaises(sqlite3.OperationalError):
                    inbox_sync.ingest_business_card_drops(daemon, inbox_dir=inbox_dir)
            row = daemon.conn.execute("SELECT media_paths_json FROM items ORDER BY id DESC LIMIT 1").fetchone()
            self.assertIsNotNone(row)
            committed_paths = [Path(x) for x in json.loads(row["media_paths_json"])]
            self.assertEqual(len(committed_paths), 2)
            for cp in committed_paths:
                self.assertTrue(cp.is_file(), f"committed media missing: {cp}")

            # Retry hits a DB error after staging its own exclusive files: must clean ONLY its own files, keeping committed media
            with mock.patch.object(inbox_sync, "DEFAULT_MEDIA_DIR", media_dir), \
                 mock.patch.object(daemon, "create_item", side_effect=sqlite3.OperationalError("database is locked")):
                with self.assertRaises(sqlite3.OperationalError):
                    inbox_sync.ingest_business_card_drops(daemon, inbox_dir=inbox_dir)
            self.assertEqual(sorted(media_dir.iterdir()), sorted(committed_paths),
                             "failed retry deleted committed card media or leaked its own files")


if __name__ == "__main__":
    unittest.main()
