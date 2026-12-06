#!/usr/bin/env python3
"""Standalone public test suite for Steer (zero private dependencies)."""

from __future__ import annotations

import base64
import json
import os
import stat
import struct
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app_icons
import balance_deck
import deck_pwa
import demo_mode
import static_assets
import steer_cli
import steer_config


def _tiny_png(width: int = 32, height: int = 32) -> bytes:
    def chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    raw = b"".join(b"\x00" + b"\x12\x15\x20\xff" * width for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


class SteerPublicReleaseTests(unittest.TestCase):
    def test_starter_config_and_strict_file_guards(self) -> None:
        cfg = steer_config.load_steer_config(use_starter_only=True)
        ws_ids = [w["id"] for w in cfg["workspaces"]]
        self.assertEqual(ws_ids, ["ops", "product", "personal"])
        self.assertEqual(cfg["app_name"], "Steer")
        self.assertEqual(cfg["default_icon"], "obsidian")

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "steer.config.json"
            p.write_text(json.dumps(cfg), encoding="utf-8")
            os.chmod(p, 0o644)  # world-readable OK, non-group/world-writable
            loaded = steer_config.load_steer_config(config_path=p)
            self.assertEqual([w["id"] for w in loaded["workspaces"]], ["ops", "product", "personal"])

            os.chmod(p, 0o660)  # group-writable MUST fail closed
            with self.assertRaises(ValueError):
                steer_config.load_steer_config(config_path=p)

            sym = Path(td) / "link.json"
            sym.symlink_to(p)
            with self.assertRaises(ValueError):
                steer_config.load_steer_config(config_path=sym)

    def test_app_icons_and_upload_security(self) -> None:
        for preset in app_icons.VALID_PRESETS:
            for sz in (180, 512):
                png = app_icons.load_preset_icon_png(preset, size=sz, static_dir=ROOT / "static")
                self.assertIsNotNone(png, f"missing pre-rendered icon {preset}-{sz}.png")
                self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))

        # Reject SVG, HTML, XML, polyglot PNG+HTML, bare 4-byte JPEG, and bare 12-byte WebP payloads
        for bad in (
            b"<svg xmlns='http://www.w3.org/2000/svg'></svg>",
            b"<html><script>alert(1)</script></html>",
            b"<?xml version='1.0'?><svg/>",
            _tiny_png() + b"<script>alert(1)</script>",
            b"\x89PNG\r\n\x1a\n<svg>polyglot</svg>",
            b"\xff\xd8\xff\xe0",
            b"RIFF\x04\x00\x00\x00WEBP",
            _tiny_png(2049, 32),
        ):
            with self.assertRaises(ValueError):
                app_icons.validate_custom_icon_bytes(bad)

        with tempfile.TemporaryDirectory() as td:
            assets = Path(td) / "assets"
            ctype, fname = app_icons.save_custom_icon(assets, _tiny_png())
            self.assertEqual((ctype, fname), ("image/png", "custom-icon.png"))
            saved = assets / "custom-icon.png"
            self.assertEqual(stat.S_IMODE(saved.stat().st_mode), 0o600)
            self.assertTrue(app_icons.has_custom_icon(assets))
            # Verify no-Pillow fails closed without replacing existing icon
            orig_bytes = saved.read_bytes()
            orig_pil = app_icons._PILImage
            app_icons._PILImage = None
            try:
                with self.assertRaises(ValueError):
                    app_icons.save_custom_icon(assets, _tiny_png())
                self.assertEqual(saved.read_bytes(), orig_bytes)
            finally:
                app_icons._PILImage = orig_pil
            app_icons.clear_custom_icon(assets)
            self.assertFalse(app_icons.has_custom_icon(assets))

    def test_starter_balance_deck_valid(self) -> None:
        raw = json.loads((ROOT / "balance-deck.starter.json").read_text(encoding="utf-8"))
        catalog = balance_deck.parse_balance_catalog(raw)
        self.assertIsNotNone(catalog)
        self.assertGreaterEqual(len(catalog["cards"]), 10)

    def test_demo_refuses_non_loopback_and_serves_full_flow(self) -> None:
        for bad_host in ("0.0.0.0", "::", "192.168.1.5", "10.0.0.2"):
            with self.assertRaises(ValueError):
                demo_mode.validate_demo_host(bad_host)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db_path = root / "demo.db"
            demo_mode.seed_demo_workspace(db_path, root / "assets", root / "balance-deck" / "deck.json")
            srv = deck_pwa.run_server(
                host="127.0.0.1",
                port=0,
                db_path=db_path,
                demo_mode=True,
                config=steer_config.load_steer_config(use_starter_only=True),
            )
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                base = f"http://127.0.0.1:{port}"
                # Root shell & config & state work unauthenticated on loopback in --demo
                with urllib.request.urlopen(f"{base}/") as r:
                    self.assertEqual(r.status, 200)
                    self.assertIn(b"Decision Deck", r.read())
                with urllib.request.urlopen(f"{base}/api/config") as r:
                    cfg = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(cfg["demo_mode"])
                with urllib.request.urlopen(f"{base}/api/state") as r:
                    st = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(len(st["items"]), 4)
                    self.assertGreaterEqual(len(st["balance_deck"]["cards"]), 10)
                    notice_item = next(i for i in st["items"] if i["kind"] == "notice")
                    first_code = notice_item["code"]
                    first_rev = notice_item.get("revision_count", 1)
                with urllib.request.urlopen(f"{base}/api/system") as r:
                    sys_data = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(sys_data["level"], "ok")
                # Push routes are disabled in --demo mode (never load live VAPID)
                with self.assertRaises(urllib.error.HTTPError) as push_err:
                    urllib.request.urlopen(f"{base}/api/push/key")
                self.assertEqual(push_err.exception.code, 403)
                # Switch icon preset live
                req = urllib.request.Request(
                    f"{base}/api/appearance/icon",
                    data=json.dumps({"preset": "forest"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req) as r:
                    ap = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(ap["icon_preset"], "forest")
                # Upload custom PNG icon
                req_up = urllib.request.Request(
                    f"{base}/api/appearance/icon/upload",
                    data=json.dumps({"data_base64": base64.b64encode(_tiny_png()).decode("ascii")}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_up) as r:
                    ap2 = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(ap2["icon_preset"], "custom")
                    self.assertTrue(ap2["has_custom_icon"])
                # 1-tap decide works in demo
                req_dec = urllib.request.Request(
                    f"{base}/api/decide",
                    data=json.dumps({"code": first_code, "decision": "ack", "expected_revision": first_rev}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_dec) as r:
                    dec = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(dec["code"], first_code)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_steer_cli_visual_check_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            svg = Path(td) / "ok.svg"
            svg.write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" width="360" height="160" viewBox="0 0 360 160">'
                '<rect width="360" height="160" fill="#121520"/>'
                '<text x="16" y="36" font-size="14" fill="#EEE8DC">Latency</text>'
                '</svg>',
                encoding="utf-8",
            )
            res = steer_cli.lint_visual_html(svg.read_text(encoding="utf-8"))
            self.assertTrue(res["ok"], res)


if __name__ == "__main__":
    unittest.main()
