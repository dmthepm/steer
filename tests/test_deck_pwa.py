#!/usr/bin/env python3
"""Operator theme preferences API: GET/PUT /api/preferences (auth, validation, persistence, snapshot refresh)."""

from __future__ import annotations

import json
import socket
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_pwa
import desk_d
import steer_config

TOKEN = "tok_prefs_test_123456789abcdef"


class PreferencesApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "desk.db"
        self.snap_base = self.root / "snaps"
        self.snap_base.mkdir(mode=0o755)
        self.local = steer_config.get_config()["local_owner"]
        self.biz = next(k for k in desk_d.OWNERS if k != self.local)
        (self.snap_base / self.biz).mkdir(mode=0o750)
        self.app = deck_pwa.DeckApp(
            db_path=self.db_path, token=TOKEN, dry_run_deliveries=True,
            config=steer_config.load_steer_config(use_starter_only=True), snapshot_base_dir=self.snap_base,
        )
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        srv = ThreadingHTTPServer(("127.0.0.1", port), deck_pwa.make_handler(self.app))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.base = f"http://127.0.0.1:{port}"

    def _req(self, method: str, path: str, body=None, *, token=TOKEN, ctype="application/json"):
        headers = {}
        data = None
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
            headers["Content-Type"] = ctype
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode("utf-8") or "{}")
            finally:
                exc.close()

    def test_get_defaults_to_classic_dark(self) -> None:
        status, body = self._req("GET", "/api/preferences")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["theme"]["resolved"], "classic-dark")
        self.assertEqual(body["theme"]["tokens"]["bg"], "#111110")

    def test_requires_auth_for_get_and_put(self) -> None:
        self.assertEqual(self._req("GET", "/api/preferences", token=None)[0], 401)
        self.assertEqual(self._req("PUT", "/api/preferences", {"theme": "kyoto"}, token=None)[0], 401)
        self.assertEqual(self._req("PUT", "/api/preferences", {"theme": "kyoto"}, token="wrong")[0], 401)
        self.assertEqual(self._req("GET", "/api/preferences")[1]["theme"]["resolved"], "classic-dark")

    def test_put_persists_resolves_and_refreshes_workspace_snapshot(self) -> None:
        status, body = self._req("PUT", "/api/preferences", {"theme": "classic", "scheme": "light"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["theme"]["resolved"], "classic-light")
        self.assertEqual(self._req("GET", "/api/preferences")[1]["theme"]["resolved"], "classic-light")
        snap = json.loads((self.snap_base / self.biz / "steer-cards.json").read_text(encoding="utf-8"))
        self.assertEqual(snap["operator_theme"]["resolved"], "classic-light")
        status, body = self._req("PUT", "/api/preferences", {"theme": "kyoto", "scheme": "light"})
        self.assertEqual((status, body["theme"]["scheme"]), (200, "dark"))
        snap = json.loads((self.snap_base / self.biz / "steer-cards.json").read_text(encoding="utf-8"))
        self.assertEqual(snap["operator_theme"]["resolved"], "kyoto")

    def test_put_rejects_invalid_input_without_changing_state(self) -> None:
        self._req("PUT", "/api/preferences", {"theme": "forest"})
        bad_bodies = [
            {"theme": "neon"},
            {"theme": "kyoto", "scheme": "sepia"},
            {"theme": None},
            {},
            {"theme": "kyoto", "extra": 1},
            ["kyoto"],
            {"theme": "</style><script>"},
        ]
        for bad in bad_bodies:
            status, body = self._req("PUT", "/api/preferences", bad)
            self.assertEqual(status, 400, (bad, body))
        self.assertEqual(self._req("PUT", "/api/preferences", b"{not json")[0], 400)
        self.assertEqual(self._req("PUT", "/api/preferences", {"theme": "kyoto"}, ctype="text/plain")[0], 415)
        self.assertEqual(self._req("PUT", "/api/preferences", b"{" + b" " * 70000 + b"}")[0], 413)
        self.assertEqual(self._req("PUT", "/api/appearance", {"theme": "kyoto"})[0], 404)
        self.assertEqual(self._req("GET", "/api/preferences")[1]["theme"]["resolved"], "forest")

    def test_demo_mode_never_exports_snapshots(self) -> None:
        demo = deck_pwa.DeckApp(db_path=self.root / "demo.db", demo_mode=True, snapshot_base_dir=self.snap_base)
        self.assertIsNone(demo._preferences_snapshot_dir())
        self.assertEqual(demo.set_preferences("paper")["theme"]["resolved"], "paper")
        self.assertFalse((self.snap_base / self.biz / "steer-cards.json").exists())


class PwaThemeSyncContractTests(unittest.TestCase):
    def test_settings_app_and_deck_wire_theme_sync(self) -> None:
        settings = (ROOT / "static/js/settings.js").read_text(encoding="utf-8")
        app = (ROOT / "static/js/app.js").read_text(encoding="utf-8")
        deck = (ROOT / "static/js/deck.js").read_text(encoding="utf-8")
        set_theme = settings.split("function setTheme(value) {", 1)[1].split("\n}\n", 1)[0]
        self.assertIn("syncThemePreference(key);", set_theme)
        self.assertIn('"/api/preferences"', settings)
        self.assertIn('method: "PUT"', settings)
        self.assertIn("demo_mode) return;", settings.split("function syncThemePreference", 1)[1].split("\n}\n", 1)[0])
        self.assertIn('syncThemePreference(savedTheme || "classic")', app)
        self.assertIn("onclick=\"showVisualQuickSteer(event, '${code}')\">Show visual</button>", deck)
        self.assertIn("active theme: ${key} / ${scheme}; use var(--steer-*) tokens", deck)


if __name__ == "__main__":
    unittest.main()
