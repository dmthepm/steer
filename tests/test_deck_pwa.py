#!/usr/bin/env python3
"""Operator theme preferences API: GET/PUT /api/preferences (auth, validation, persistence, snapshot refresh)."""

from __future__ import annotations

import http.client
import json
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_pwa
import desk_d
import steer_cli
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

    def test_get_defaults_to_dither_dark(self) -> None:
        status, body = self._req("GET", "/api/preferences")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["theme"]["resolved"], "dither-dark")
        self.assertEqual(body["theme"]["tokens"]["bg"], "#0B0B0C")

    def test_requires_auth_for_get_and_put(self) -> None:
        self.assertEqual(self._req("GET", "/api/preferences", token=None)[0], 401)
        self.assertEqual(self._req("GET", "/api/ping", token=None)[0], 401)
        self.assertEqual(self._req("PUT", "/api/preferences", {"theme": "kyoto"}, token=None)[0], 401)
        self.assertEqual(self._req("PUT", "/api/preferences", {"theme": "kyoto"}, token="wrong")[0], 401)
        self.assertEqual(self._req("GET", "/api/preferences")[1]["theme"]["resolved"], "dither-dark")

    def test_put_persists_resolves_and_refreshes_workspace_snapshot(self) -> None:
        status, body = self._req("PUT", "/api/preferences", {"theme": "paper", "scheme": "light"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["theme"]["resolved"], "paper-light")
        self.assertEqual(self._req("GET", "/api/preferences")[1]["theme"]["resolved"], "paper-light")
        snap = json.loads((self.snap_base / self.biz / "steer-cards.json").read_text(encoding="utf-8"))
        self.assertEqual(snap["operator_theme"]["resolved"], "paper-light")
        status, body = self._req("PUT", "/api/preferences", {"theme": "kyoto", "scheme": "light"})
        self.assertEqual((status, body["theme"]["scheme"]), (200, "dark"))
        snap = json.loads((self.snap_base / self.biz / "steer-cards.json").read_text(encoding="utf-8"))
        self.assertEqual(snap["operator_theme"]["resolved"], "kyoto")
        for scheme in ("light", "dark"):
            status, body = self._req("PUT", "/api/preferences", {"theme": "dither", "scheme": scheme})
            self.assertEqual((status, body["theme"]["scheme"], body["theme"]["resolved"]), (200, scheme, f"dither-{scheme}"))
            snap = json.loads((self.snap_base / self.biz / "steer-cards.json").read_text(encoding="utf-8"))
            self.assertEqual(snap["operator_theme"]["resolved"], f"dither-{scheme}")

    def test_delivery_and_wake_preset_immediately_refresh_workspace_snapshot(self) -> None:
        # Regression test: after the operator answers a workspace Decision and delivery drains,
        # steer-cards.json immediately carries status=delivered and reply_text (no wait for the next sync tick).
        class FakeTransport:
            def deliver(self, owner, target, prompt):
                return ("delivered", "ok")

        app = deck_pwa.DeckApp(
            db_path=self.root / "deliver.db", token=TOKEN, dry_run_deliveries=False,
            transport=FakeTransport(),
            config=steer_config.load_steer_config(use_starter_only=True), snapshot_base_dir=self.snap_base,
        )
        d = app._open()
        try:
            item = d.create_item(
                owner=self.biz, kind="question", subject="Promote rule?",
                body="Approve rule promotion.",
                context="## Rule\n> Keep it crisp.",
                options=[{"key": "A", "label": "Add rule"}, {"key": "B", "label": "Skip"}],
            )
        finally:
            d.close()
        res = app.decide(item["code"], decision="option", note="A: Add rule", idempotency_key="idemp-snap-1", delay_seconds=0)
        self.assertEqual(res["drain"]["delivered"], 1)
        snap = json.loads((self.snap_base / self.biz / "steer-cards.json").read_text(encoding="utf-8"))
        card = next(c for c in snap["cards"] if c["code"] == item["code"])
        self.assertEqual(card["status"], "delivered")
        self.assertEqual(card["reply_text"], "A: Add rule")
        # Toggling Blocked agents also refreshes wake_guard_enabled in the snapshot immediately.
        self.assertIs(snap["wake_guard_enabled"], False)
        app.set_routine_preset("agent-blocked", {"enabled": True}, idempotency_key="idemp-wake-1")
        snap2 = json.loads((self.snap_base / self.biz / "steer-cards.json").read_text(encoding="utf-8"))
        self.assertIs(snap2["wake_guard_enabled"], True)

    def test_put_migrates_retired_theme_keys_from_stale_pwas(self) -> None:
        # HS328: a PWA cached before the cut still PUTs classic / forest / ceramic; each lands on its survivor.
        for old, scheme, want_theme, want_resolved in (
            ("classic", "light", "dither", "dither-light"),
            ("classic", "dark", "dither", "dither-dark"),
            ("forest", "light", "kyoto", "kyoto"),
            ("ceramic", "dark", "paper", "paper-dark"),
            ("ceramic", "light", "paper", "paper-light"),
        ):
            status, body = self._req("PUT", "/api/preferences", {"theme": old, "scheme": scheme})
            self.assertEqual(status, 200, (old, body))
            self.assertEqual((body["theme"]["theme"], body["theme"]["resolved"]), (want_theme, want_resolved))
            got = self._req("GET", "/api/preferences")[1]["theme"]
            self.assertEqual((got["theme"], got["resolved"]), (want_theme, want_resolved))
            snap = json.loads((self.snap_base / self.biz / "steer-cards.json").read_text(encoding="utf-8"))
            self.assertEqual(snap["operator_theme"]["resolved"], want_resolved)

    def test_put_rejects_invalid_input_without_changing_state(self) -> None:
        self._req("PUT", "/api/preferences", {"theme": "kyoto"})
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
        self.assertEqual(self._req("GET", "/api/preferences")[1]["theme"]["resolved"], "kyoto")

    def _visual_theme(self) -> str:
        return steer_cli.resolve_active_visual_theme(
            db_path=self.db_path, snapshot_dir=self.snap_base, override_user=steer_cli.OPERATOR_USERNAME
        )["resolved"]

    def _snap_theme(self) -> str:
        return json.loads((self.snap_base / self.biz / "steer-cards.json").read_text(encoding="utf-8"))["operator_theme"]["resolved"]

    def test_surface_light_desktop_never_overrides_dark_phone(self) -> None:
        status, body = self._req("PUT", "/api/preferences", {"theme": "dither", "scheme": "dark", "surface": "phone"})
        self.assertEqual((status, body["theme"]["resolved"]), (200, "dither-dark"))
        for _ in range(2):  # the desktop app re-reports on every foreground
            status, body = self._req("PUT", "/api/preferences", {"theme": "dither", "scheme": "light", "surface": "desktop"})
            self.assertEqual((status, body["theme"]["resolved"]), (200, "dither-dark"), body)
        # Stale cached clients send no surface; they count as desktop and cannot flip the phone either.
        self.assertEqual(self._req("PUT", "/api/preferences", {"theme": "paper", "scheme": "light"})[1]["theme"]["resolved"], "dither-dark")
        self.assertEqual(self._req("GET", "/api/preferences")[1]["theme"]["resolved"], "dither-dark")
        self.assertEqual(self._visual_theme(), "dither-dark")
        self.assertEqual(self._snap_theme(), "dither-dark")
        d = desk_d.DeskDaemon(self.db_path)
        try:
            stored = json.loads(d.conn.execute("SELECT value FROM meta WHERE key = 'operator_theme'").fetchone()[0])
        finally:
            d.close()
        # Backward-compatible top level (what steer_cli and older readers use) mirrors the phone's report.
        self.assertEqual((stored["theme"], stored["scheme"]), ("dither", "dark"))
        self.assertTrue(stored["updated_at"])
        self.assertEqual(stored["surfaces"]["phone"]["scheme"], "dark")
        self.assertEqual((stored["surfaces"]["desktop"]["theme"], stored["surfaces"]["desktop"]["scheme"]), ("paper", "light"))

    def test_surface_phone_switching_scheme_or_theme_still_lands(self) -> None:
        self._req("PUT", "/api/preferences", {"theme": "dither", "scheme": "dark", "surface": "phone"})
        self._req("PUT", "/api/preferences", {"theme": "dither", "scheme": "light", "surface": "desktop"})
        status, body = self._req("PUT", "/api/preferences", {"theme": "dither", "scheme": "light", "surface": "phone"})
        self.assertEqual((status, body["theme"]["resolved"]), (200, "dither-light"))
        self.assertEqual((self._visual_theme(), self._snap_theme()), ("dither-light", "dither-light"))
        # A manual Settings pick on the phone takes effect at once.
        self.assertEqual(self._req("PUT", "/api/preferences", {"theme": "kyoto", "surface": "phone"})[1]["theme"]["resolved"], "kyoto")
        self.assertEqual((self._visual_theme(), self._snap_theme()), ("kyoto", "kyoto"))

    def test_surface_desktop_only_operator_uses_the_desktop_theme(self) -> None:
        for theme, scheme, want in (("dither", "light", "dither-light"), ("paper", "dark", "paper-dark"), ("kyoto", "light", "kyoto")):
            status, body = self._req("PUT", "/api/preferences", {"theme": theme, "scheme": scheme, "surface": "desktop"})
            self.assertEqual((status, body["theme"]["resolved"]), (200, want))
            self.assertEqual((self._visual_theme(), self._snap_theme()), (want, want))

    def test_surface_legacy_row_and_bad_surface(self) -> None:
        d = desk_d.DeskDaemon(self.db_path)
        try:  # an untagged legacy row still reads, and the first tagged report replaces it cleanly
            d.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('operator_theme', ?)",
                           (json.dumps({"theme": "paper", "scheme": "light", "updated_at": "x"}),))
            if d.conn.in_transaction:
                d.conn.commit()
            self.assertEqual(d.get_operator_theme()["resolved"], "paper-light")
            self.assertEqual(d.set_operator_theme("dither", "light", "desktop")["resolved"], "dither-light")
            self.assertEqual(d.set_operator_theme("dither", "dark", "phone")["resolved"], "dither-dark")
            with self.assertRaises(ValueError):
                d.set_operator_theme("dither", "light", "tablet")
            self.assertEqual(d.get_operator_theme()["resolved"], "dither-dark")
        finally:
            d.close()
        for bad in ({"theme": "dither", "surface": "tablet"}, {"theme": "dither", "surface": 1}, {"surface": "phone"},
                    {"fyi_quiet_hours": {"enabled": True}, "surface": "phone"}):
            self.assertEqual(self._req("PUT", "/api/preferences", bad)[0], 400, bad)
        self.assertEqual(self._req("GET", "/api/preferences")[1]["theme"]["resolved"], "dither-dark")

    def _stored_prefs(self):
        d = desk_d.DeskDaemon(self.db_path)
        try:
            return {k: d.conn.execute("SELECT value FROM meta WHERE key = ?", (k,)).fetchone()
                    for k in ("operator_theme", "fyi_quiet_hours")}
        finally:
            d.close()

    def test_surface_explicit_null_is_rejected_without_mutation(self) -> None:
        self.assertEqual(self._req("PUT", "/api/preferences", {"theme": "paper", "scheme": "dark"})[0], 200)
        before = (self._stored_prefs(), self._snap_theme())
        quiet = {"enabled": False, "start_hour": 20, "end_hour": 6, "timezone": "UTC"}
        for bad in ({"theme": "dither", "scheme": "light", "surface": None},
                    {"theme": "dither", "scheme": "light", "surface": None, "fyi_quiet_hours": quiet}):
            status, body = self._req("PUT", "/api/preferences", bad)
            self.assertEqual(status, 400, (bad, body))
            self.assertEqual((self._stored_prefs(), self._snap_theme()), before, bad)
        with self.assertRaises(ValueError):  # the app method validates a bad surface before either write too
            self.app.set_preferences("dither", "light", surface="tablet", fyi_quiet_hours=quiet)
        self.assertEqual((self._stored_prefs(), self._snap_theme()), before)
        self.assertEqual(self._visual_theme(), "paper-dark")
        # Old clients that omit the field still land as desktop.
        status, body = self._req("PUT", "/api/preferences", {"theme": "dither", "scheme": "light"})
        self.assertEqual((status, body["theme"]["resolved"]), (200, "dither-light"))
        self.assertEqual((self._visual_theme(), self._snap_theme()), ("dither-light", "dither-light"))

    def test_older_put_export_never_overwrites_newer_put_snapshot(self) -> None:
        # The desktop PUT's export pauses right after reading the theme; the phone PUT commits meanwhile, then the
        # desktop export resumes. The workspace snapshot must end on the phone's theme, matching the DB and CLI.
        import inbox_sync

        real_export = inbox_sync.export_business_card_snapshots
        paused, release = threading.Event(), threading.Event()
        calls = []

        def export(daemon, base_dir):
            calls.append(base_dir)
            if len(calls) == 1:
                real_get = daemon.get_operator_theme

                def get_then_pause():
                    theme = real_get()
                    paused.set()
                    self.assertTrue(release.wait(5))
                    return theme

                daemon.get_operator_theme = get_then_pause
            return real_export(daemon, base_dir)

        results = {}

        def put(name, surface, scheme):
            results[name] = self._req("PUT", "/api/preferences", {"theme": "dither", "scheme": scheme, "surface": surface})

        with mock.patch.object(inbox_sync, "export_business_card_snapshots", export):
            desk = threading.Thread(target=put, args=("desktop", "desktop", "light"), name="desktop")
            desk.start()
            self.assertTrue(paused.wait(5))
            phone = threading.Thread(target=put, args=("phone", "phone", "dark"), name="phone")
            phone.start()
            for _ in range(500):  # wait until the phone PUT has committed its theme
                if self._visual_theme() == "dither-dark":
                    break
                time.sleep(0.01)
            self.assertEqual(self._visual_theme(), "dither-dark")
            release.set()
            desk.join(5)
            phone.join(5)
        self.assertEqual((results["desktop"][0], results["phone"][0]), (200, 200))
        self.assertEqual(results["phone"][1]["theme"]["resolved"], "dither-dark")
        self.assertEqual(len(calls), 2)
        self.assertEqual(self._req("GET", "/api/preferences")[1]["theme"]["resolved"], "dither-dark")
        self.assertEqual((self._visual_theme(), self._snap_theme()), ("dither-dark", "dither-dark"))

    def test_demo_mode_never_exports_snapshots(self) -> None:
        demo = deck_pwa.DeckApp(db_path=self.root / "demo.db", demo_mode=True, snapshot_base_dir=self.snap_base)
        self.assertIsNone(demo._preferences_snapshot_dir())
        self.assertEqual(demo.set_preferences("paper", "light")["theme"]["resolved"], "paper-light")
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
        self.assertIn('syncThemePreference(savedTheme || "dither")', app)
        # HS658b: hidden pages, browser tabs and automated browsers never report; the foreground app re-reports.
        self.assertIn("if (!canReportRenderedTheme()) return;", settings.split("function syncThemePreference", 1)[1])
        # Every report names its surface so the server can prefer the phone's theme.
        self.assertIn("surface: themeReportSurface()", settings.split("function syncThemePreference", 1)[1])
        visible = settings.split('document.addEventListener("visibilitychange"', 1)[1].split("});", 1)[0]
        self.assertIn('visible") syncThemePreference(activeThemeKey(), false)', visible)
        # The Show visual note itself lives in the shared core; the PWA passes its active theme at tap time.
        self.assertIn("window.SteerCore.quickSteerChips(item, quickSteerThemeOpts())", deck)
        core = (ROOT / "shared/steer_core.js").read_text(encoding="utf-8")
        self.assertIn("active theme: ${theme} / ${scheme}; ", core)


class PwaCookieAndCsrfTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.token = "tok-hs277-secret-value-123456"
        self.app = deck_pwa.DeckApp(
            db_path=self.root / "desk.db",
            token=self.token,
            dry_run_deliveries=True,
            snapshot_base_dir=self.root / "snaps",
        )
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), deck_pwa.make_handler(self.app))
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(timeout=2)
        self.tmp.cleanup()

    def _raw(self, method: str, path: str, body: bytes = b"", headers: dict | None = None) -> tuple[int, dict, bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            res = conn.getresponse()
            hdrs = {k.lower(): v for k, v in res.getheaders()}
            return res.status, hdrs, res.read()
        finally:
            conn.close()

    def test_login_sets_samesite_lax_cookie_and_get_root_slides_max_age_only_for_cookie_auth(self) -> None:
        expected_cookie = f"desk_token={self.token}; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=2592000"

        # POST /login sets SameSite=Lax + HttpOnly + Secure + Max-Age=2592000
        status, hdrs, _ = self._raw(
            "POST",
            "/login",
            body=json.dumps({"token": self.token}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Origin": f"http://127.0.0.1:{self.port}",
                "Sec-Fetch-Site": "same-origin",
            },
        )
        self.assertEqual(status, 303)
        self.assertEqual(hdrs.get("set-cookie"), expected_cookie)
        self.assertEqual(hdrs.get("cache-control"), "no-store")

        # GET / with valid cookie refreshes Max-Age cleanly
        status_c, hdrs_c, _ = self._raw("GET", "/", headers={"Cookie": f"desk_token={self.token}"})
        self.assertEqual(status_c, 200)
        self.assertEqual(hdrs_c.get("set-cookie"), expected_cookie)
        self.assertEqual(hdrs_c.get("cache-control"), "no-store")

        # GET / with Bearer header does NOT mint a cookie
        status_b, hdrs_b, _ = self._raw("GET", "/", headers={"Authorization": f"Bearer {self.token}"})
        self.assertEqual(status_b, 200)
        self.assertIsNone(hdrs_b.get("set-cookie"))

        # Unauthenticated GET / returns 401 and never sets a cookie
        status_u, hdrs_u, _ = self._raw("GET", "/")
        self.assertEqual(status_u, 401)
        self.assertIsNone(hdrs_u.get("set-cookie"))

    def test_wrong_token_login_returns_401_login_page_without_crashing(self) -> None:
        same_origin = {"Origin": f"http://127.0.0.1:{self.port}", "Sec-Fetch-Site": "same-origin"}
        cases = [
            ("application/json", json.dumps({"token": "wrong-token"}).encode("utf-8")),
            ("application/x-www-form-urlencoded", b"token=wrong-token"),
            ("application/json", json.dumps({"token": ""}).encode("utf-8")),
        ]
        for ctype, body in cases:
            status, hdrs, raw = self._raw("POST", "/login", body=body, headers={"Content-Type": ctype, **same_origin})
            self.assertEqual(status, 401, f"{ctype} {body!r}")
            self.assertTrue(hdrs.get("content-type", "").startswith("text/html"))
            self.assertIsNone(hdrs.get("set-cookie"))
            self.assertIn(b"<html", raw.lower())
            self.assertNotIn(self.token.encode("utf-8"), raw)
        # The server must still answer normally after the wrong-token attempts.
        status_ok, _, _ = self._raw(
            "POST",
            "/login",
            body=json.dumps({"token": self.token}).encode("utf-8"),
            headers={"Content-Type": "application/json", **same_origin},
        )
        self.assertEqual(status_ok, 303)

    def test_demo_mode_get_root_never_sets_cookie(self) -> None:
        demo_app = deck_pwa.DeckApp(db_path=self.root / "demo.db", demo_mode=True)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), deck_pwa.make_handler(demo_app))
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
            conn.request("GET", "/")
            res = conn.getresponse()
            hdrs = {k.lower(): v for k, v in res.getheaders()}
            res.read()
            conn.close()
            self.assertEqual(res.status, 200)
            self.assertIsNone(hdrs.get("set-cookie"))
        finally:
            srv.shutdown()
            srv.server_close()
            t.join(timeout=2)

    def test_csrf_blocks_cross_site_mutations_and_allows_same_origin_and_proxy(self) -> None:
        base_hdrs = {
            "Content-Type": "application/json",
            "Cookie": f"desk_token={self.token}",
        }
        payload = json.dumps({"theme": "kyoto"}).encode("utf-8")

        # Cross-site Sec-Fetch-Site, Origin, Origin: null, Referer, URL parse errors, scheme mismatches,
        # and malformed/inconsistent proxy headers blocked with 403 on PUT & POST (never 500)
        bad_cases = [
            {"Sec-Fetch-Site": "cross-site", "Origin": f"http://127.0.0.1:{self.port}"},
            {"Sec-Fetch-Site": "same-site", "Origin": f"http://127.0.0.1:{self.port}"},
            {"Origin": "https://evil.example"},
            {"Origin": "null"},
            {"Origin": f"http://127.0.0.1:{self.port}/extra"},
            {"Origin": f"https://127.0.0.1:{self.port}"},  # scheme mismatch against direct HTTP
            {"Origin": "https://[::1"},  # malformed IPv6 URL parse error -> 403
            {"Origin": "https://127.0.0.1:99999"},  # out-of-range port parse error -> 403
            {"Referer": "https://evil.example/page"},
            {"Referer": "https://[::1/bad"},  # malformed Referer parse error -> 403
            {"X-Forwarded-Proto": "https", "Origin": f"https://127.0.0.1:{self.port}"},  # loopback Host without XFH
            {"X-Forwarded-Host": "steer.example.ts.net", "Origin": "https://steer.example.ts.net"},  # XFH without XFP
            {
                "X-Forwarded-Host": "steer.example.ts.net",
                "X-Forwarded-Proto": "ftp",
                "Origin": "https://steer.example.ts.net",
            },
            {
                "Host": "a.example",
                "X-Forwarded-Host": "b.example",
                "X-Forwarded-Proto": "https",
                "Origin": "https://b.example",
            },
            {
                "X-Forwarded-Host": "steer.example.ts.net",
                "X-Forwarded-Proto": "https",
                "Origin": "http://steer.example.ts.net",
            },
        ]
        for extra in bad_cases:
            st_put, _, _ = self._raw("PUT", "/api/preferences", payload, {**base_hdrs, **extra})
            self.assertEqual(st_put, 403, f"PUT should reject {extra}")
            st_post, _, _ = self._raw(
                "POST",
                "/login",
                json.dumps({"token": self.token}).encode("utf-8"),
                {"Content-Type": "application/json", **extra},
            )
            self.assertEqual(st_post, 403, f"POST /login should reject {extra}")

        # Headerless cookie mutations (no Origin, Referer, or Sec-Fetch-Site) MUST fail closed with 403
        st_hl_put, _, _ = self._raw("PUT", "/api/preferences", payload, base_hdrs)
        self.assertEqual(st_hl_put, 403)
        st_hl_post, _, _ = self._raw("POST", "/api/dump", json.dumps({"text": "ops: hello"}).encode("utf-8"), base_hdrs)
        self.assertEqual(st_hl_post, 403)

        # Same-origin direct loopback allowed
        st_ok, _, _ = self._raw(
            "PUT",
            "/api/preferences",
            payload,
            {**base_hdrs, "Origin": f"http://127.0.0.1:{self.port}", "Sec-Fetch-Site": "same-origin"},
        )
        self.assertEqual(st_ok, 200)

        # Same-origin behind loopback TLS proxy rewriting Host (Host=127.0.0.1 + XFH + XFP) allowed
        st_proxy, _, _ = self._raw(
            "PUT",
            "/api/preferences",
            json.dumps({"theme": "forest"}).encode("utf-8"),
            {
                **base_hdrs,
                "X-Forwarded-Host": "steer.example.ts.net",
                "X-Forwarded-Proto": "https",
                "Origin": "https://steer.example.ts.net",
                "Sec-Fetch-Site": "same-origin",
            },
        )
        self.assertEqual(st_proxy, 200)

        # Same-origin behind tailscale serve preserving Host (Host=steer.example.ts.net + XFP=https) allowed
        st_ts, _, _ = self._raw(
            "PUT",
            "/api/preferences",
            json.dumps({"theme": "ceramic"}).encode("utf-8"),
            {
                **base_hdrs,
                "Host": "steer.example.ts.net",
                "X-Forwarded-Proto": "https",
                "Origin": "https://steer.example.ts.net",
                "Sec-Fetch-Site": "same-origin",
            },
        )
        self.assertEqual(st_ts, 200)

        # Non-browser Bearer CLI requests with no browser headers preserved on PUT & POST
        st_cli_put, _, _ = self._raw(
            "PUT",
            "/api/preferences",
            json.dumps({"theme": "paper"}).encode("utf-8"),
            {"Content-Type": "application/json", "Authorization": f"Bearer {self.token}"},
        )
        self.assertEqual(st_cli_put, 200)
        st_cli_post, _, _ = self._raw(
            "POST",
            "/api/dump",
            json.dumps({"text": "ops: hello from cli"}).encode("utf-8"),
            {"Content-Type": "application/json", "Authorization": f"Bearer {self.token}"},
        )
        self.assertEqual(st_cli_post, 200)

    def test_explicit_trusted_origin_overrides_forwarded_headers(self) -> None:
        with self.assertRaises(ValueError):
            deck_pwa.DeckApp(db_path=self.root / "bad.db", token=self.token, trusted_origin="https://evil.example/path")

        pinned_app = deck_pwa.DeckApp(
            db_path=self.root / "pinned.db",
            token=self.token,
            trusted_origin="https://pinned.example.ts.net:443",
        )
        srv = ThreadingHTTPServer(("127.0.0.1", 0), deck_pwa.make_handler(pinned_app))
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            def raw(hdrs: dict) -> int:
                conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
                try:
                    conn.request("PUT", "/api/preferences", body=b'{"theme":"kyoto"}', headers=hdrs)
                    res = conn.getresponse()
                    res.read()
                    return res.status
                finally:
                    conn.close()

            base = {"Content-Type": "application/json", "Cookie": f"desk_token={self.token}"}
            # Spoofed X-Forwarded-* cannot override pinned trusted_origin
            self.assertEqual(
                raw({**base, "X-Forwarded-Host": "spoof.example", "X-Forwarded-Proto": "https", "Origin": "https://spoof.example"}),
                403,
            )
            # Scheme mismatch rejected
            self.assertEqual(raw({**base, "Origin": "http://pinned.example.ts.net"}), 403)
            # Exact pinned origin accepted even with loopback Host and no X-Forwarded-*
            self.assertEqual(raw({**base, "Origin": "https://pinned.example.ts.net", "Sec-Fetch-Site": "same-origin"}), 200)
        finally:
            srv.shutdown()
            srv.server_close()
            t.join(timeout=2)


class LegacyBridgeAbsentTests(unittest.TestCase):
    """A configured legacy ledger without the retired bridge module never crashes a delivered decision."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.biz = next(k for k in desk_d.OWNERS if k != steer_config.get_config()["local_owner"])
        patcher = mock.patch.object(deck_pwa, "legacy_bridge", None)
        patcher.start()
        self.addCleanup(patcher.stop)
        # Count every delivery as receipted so both paths reach the legacy close branch.
        receipt = mock.patch.object(
            desk_d.DeskDaemon, "has_delivered_receipt",
            return_value={"delivery_id": "dlv-1", "delivered_at": "2026-01-01T00:00:00Z"},
        )
        self.receipt = receipt.start()
        self.addCleanup(receipt.stop)

        class FakeTransport:
            def deliver(self, owner, target, prompt):
                return ("delivered", "ok")

        self.app = deck_pwa.DeckApp(
            db_path=self.root / "legacy.db", token=TOKEN, dry_run_deliveries=False, transport=FakeTransport(),
            config=steer_config.load_steer_config(use_starter_only=True), legacy_ledger=self.root / "ledger.json",
        )

    def _question(self) -> str:
        d = self.app._open()
        try:
            return d.create_item(
                owner=self.biz, kind="question", subject="Keep the rule?", body="Approve the rule.",
                options=[{"key": "A", "label": "Keep"}, {"key": "B", "label": "Drop"}],
            )["code"]
        finally:
            d.close()

    def test_immediate_decision_reports_legacy_not_closed(self) -> None:
        res = self.app.decide(self._question(), decision="option", note="A: Keep", idempotency_key="legacy-now", delay_seconds=0)
        self.assertEqual(res["drain"]["delivered"], 1)
        self.assertIs(res["legacy_closed"], False)
        self.receipt.assert_not_called()

    def test_background_finalize_skips_the_absent_bridge(self) -> None:
        with mock.patch.object(deck_pwa.threading, "Timer") as timer:
            res = self.app.decide(self._question(), decision="option", note="A: Keep", idempotency_key="legacy-later", delay_seconds=1)
        args = timer.call_args.kwargs["args"]
        self.assertEqual(args[:2], (res["code"], res["decision_id"]))
        self.app._background_finalize_decision(*args)
        self.receipt.assert_not_called()
        d = self.app._open()
        try:
            status = d.conn.execute("SELECT status FROM items WHERE code = ?", (res["code"],)).fetchone()["status"]
        finally:
            d.close()
        self.assertNotEqual(status, "open")


class ClientDisconnectTests(unittest.TestCase):
    """A phone that drops mid-response costs one concise log line, never a traceback or an unhandled error."""

    class _GoneWriter:
        def __init__(self, exc: type) -> None:
            self.exc = exc

        def write(self, _data: bytes) -> int:
            raise self.exc(32, "client went away")

        def flush(self) -> None:
            pass

    def _handler(self, exc: type, path: str = "/api/state?token=secret-value"):
        handler_cls = deck_pwa.make_handler(object())
        h = handler_cls.__new__(handler_cls)
        h.wfile = self._GoneWriter(exc)
        h.request_version = "HTTP/1.1"
        h.command = "GET"
        h.path = path
        h.requestline = f"GET {path} HTTP/1.1"
        h.client_address = ("127.0.0.1", 50000)
        h.close_connection = False
        return h

    def test_send_logs_one_line_for_broken_pipe_and_connection_reset(self) -> None:
        import io
        from contextlib import redirect_stderr

        for exc in (BrokenPipeError, ConnectionResetError):
            h = self._handler(exc)
            err = io.StringIO()
            with redirect_stderr(err):
                h._send(200, b'{"ok": true}', "application/json")
            lines = err.getvalue().splitlines()
            self.assertEqual(lines, [f"deck: client disconnected ({exc.__name__}) during GET /api/state"])
            self.assertNotIn("secret-value", err.getvalue())
            self.assertNotIn("Traceback", err.getvalue())
            self.assertTrue(h.close_connection)

    def test_other_writers_are_covered_by_the_request_safety_net(self) -> None:
        import io
        from contextlib import redirect_stderr

        h = self._handler(BrokenPipeError, "/static/app.js")
        h.rfile = io.BytesIO(b"GET /static/app.js HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")

        def boom() -> None:
            raise BrokenPipeError(32, "client went away")

        h.do_GET = boom
        err = io.StringIO()
        with redirect_stderr(err):
            h.handle_one_request()
        self.assertEqual(err.getvalue().strip(), "deck: client disconnected (BrokenPipeError) during GET /static/app.js")
        self.assertTrue(h.close_connection)

    def test_unrelated_errors_still_propagate(self) -> None:
        h = self._handler(BrokenPipeError)

        class _Fail:
            def write(self, _data: bytes) -> int:
                raise OSError(5, "disk on fire")

        h.wfile = _Fail()
        with self.assertRaises(OSError):
            h._send(200, b"x", "text/plain")


if __name__ == "__main__":
    unittest.main()
