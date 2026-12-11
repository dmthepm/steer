"""D441 fast open, server and markup half.

The served shell stamps every asset URL with its content hash (so a stamped URL can be kept for good),
travels gzipped, and already holds the mode banner; the boot frame reserves its space in CSS so the deck
lands without a layout shift. The service-worker and boot-script half is in test_fast_load.mjs.
"""

from __future__ import annotations

import gzip
import json
import re
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import deck_pwa  # noqa: E402
import demo_mode  # noqa: E402
import static_assets  # noqa: E402
import steer_config  # noqa: E402

STATIC = ROOT / "static"
STAMPED_RE = re.compile(r'(?:src|href)="(/(?:static/(?:css|js)/[A-Za-z0-9_.-]+|shared/steer_core\.js))\?v=([0-9a-f]{16})"')


def _get(url: str, headers: dict | None = None):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req) as res:
            return res.status, dict(res.headers.items()), res.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers.items()), exc.read()


class ShellRenderTests(unittest.TestCase):
    def test_every_shell_asset_is_stamped_with_its_content_hash(self) -> None:
        html = static_assets.render_shell_html().decode("utf-8")
        stamped = dict(STAMPED_RE.findall(html))
        expected = (
            set(static_assets.STATIC_CSS_ROUTES)
            | set(static_assets.STATIC_BODY_JS_ROUTES)
            | {static_assets.THEME_BOOT_JS_ROUTE, static_assets.SHELL_CORE_ROUTE}
        )
        self.assertEqual(set(stamped), expected)
        for route, version in stamped.items():
            self.assertEqual(version, static_assets.asset_version(route), route)
        # Nothing is left for the browser to revalidate one request at a time.
        self.assertNotRegex(html, r'(?:src|href)="/static/(?:css|js)/[^"?]+"')
        # The file on disk stays unstamped: the stamps are computed when the shell is served.
        self.assertNotIn("?v=", (STATIC / "index.html").read_text(encoding="utf-8"))

    def test_a_changed_file_changes_only_its_own_stamp(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td) / "static"
            (base / "css").mkdir(parents=True)
            (base / "js").mkdir()
            (base / "index.html").write_text(
                '<link rel="stylesheet" href="/static/css/tokens.css" />\n<script src="/static/js/app.js"></script>\n'
                '<script src="/static/js/not_allowlisted.js"></script>\n',
                encoding="utf-8",
            )
            (base / "css" / "tokens.css").write_text(":root{--a:1}", encoding="utf-8")
            (base / "js" / "app.js").write_text("let a = 1;", encoding="utf-8")
            (base / "js" / "not_allowlisted.js").write_text("let b = 1;", encoding="utf-8")
            first = dict(STAMPED_RE.findall(static_assets.render_shell_html({}, base_dir=base).decode("utf-8")))
            (base / "js" / "app.js").write_text("let a = 2;", encoding="utf-8")
            html = static_assets.render_shell_html({}, base_dir=base).decode("utf-8")
            second = dict(STAMPED_RE.findall(html))
            self.assertEqual(first["/static/css/tokens.css"], second["/static/css/tokens.css"])
            self.assertNotEqual(first["/static/js/app.js"], second["/static/js/app.js"])
            # A route outside the allowlist is never given a stamp it could be cached under.
            self.assertIn('<script src="/static/js/not_allowlisted.js"></script>', html)

    def test_mode_banner_is_in_the_shell_and_escaped(self) -> None:
        plain = static_assets.render_shell_html().decode("utf-8")
        self.assertIn(static_assets.MODE_BANNER_PLACEHOLDER, plain)
        html = static_assets.render_shell_html(banner='Dry run <script>alert(1)</script> & "more"').decode("utf-8")
        self.assertIn(
            '<div id="modeBanner" class="banner" style="display:block">'
            'Dry run &lt;script&gt;alert(1)&lt;/script&gt; &amp; "more"</div>',
            html,
        )
        self.assertNotIn("<script>alert(1)</script>", html)

    def test_gzip_negotiation_and_body_rules(self) -> None:
        self.assertTrue(static_assets.accepts_gzip("gzip, deflate, br"))
        self.assertTrue(static_assets.accepts_gzip("br;q=1.0, GZIP;q=0.5"))
        for refused in ("", "br", "identity", "gzip;q=0", "gzip; q=0.0", "gzip;q=nope", "x-gzip-like"):
            self.assertFalse(static_assets.accepts_gzip(refused), refused)
        text = b"steer " * 2000
        packed = static_assets.gzip_body(text, "application/javascript; charset=utf-8", memo_key="abc")
        self.assertEqual(gzip.decompress(packed), text)
        self.assertIs(static_assets.gzip_body(text, "application/javascript; charset=utf-8", memo_key="abc"), packed)
        self.assertIsNone(static_assets.gzip_body(b"tiny", "text/css; charset=utf-8"))
        self.assertIsNone(static_assets.gzip_body(text, "image/png"))


class ShellServingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        root = Path(cls._tmp.name)
        db_path = root / "demo.db"
        demo_mode.seed_demo_workspace(db_path, root / "assets", root / "balance-deck" / "deck.json")
        cls.srv = deck_pwa.run_server(
            host="127.0.0.1",
            port=0,
            db_path=db_path,
            demo_mode=True,
            config=steer_config.load_steer_config(use_starter_only=True),
        )
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        cls._thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls._thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.srv.shutdown()
        cls.srv.server_close()
        cls._tmp.cleanup()

    def test_shell_is_gzipped_stamped_and_carries_the_banner(self) -> None:
        status, headers, body = _get(f"{self.base}/", {"Accept-Encoding": "gzip"})
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Encoding"), "gzip")
        self.assertEqual(headers.get("Vary"), "Accept-Encoding")
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        self.assertEqual(int(headers["Content-Length"]), len(body))
        html = gzip.decompress(body).decode("utf-8")
        self.assertGreater(len(STAMPED_RE.findall(html)), 25)
        self.assertIn('id="modeBanner" class="banner" style="display:block">Interactive Demo', html)
        self.assertIn('<link rel="modulepreload" href="/shared/steer_core.js?v=', html)
        # A client that does not ask for gzip gets the same shell uncompressed.
        status, headers, plain = _get(f"{self.base}/")
        self.assertEqual(status, 200)
        self.assertNotIn("Content-Encoding", headers)
        self.assertEqual(plain.decode("utf-8"), html)

    def test_a_current_stamp_is_kept_for_good_and_any_other_url_revalidates(self) -> None:
        _, _, plain = _get(f"{self.base}/")
        stamped = dict(STAMPED_RE.findall(plain.decode("utf-8")))
        for route in ("/static/css/components.css", "/static/js/app.js", static_assets.SHELL_CORE_ROUTE):
            version = stamped[route]
            status, headers, body = _get(f"{self.base}{route}?v={version}", {"Accept-Encoding": "gzip"})
            self.assertEqual(status, 200, route)
            self.assertEqual(headers.get("Cache-Control"), static_assets.IMMUTABLE_CACHE_CONTROL, route)
            self.assertEqual(headers.get("ETag"), f'"{version}"', route)
            self.assertEqual(headers.get("Content-Encoding"), "gzip", route)
            self.assertEqual(headers.get("Vary"), "Accept-Encoding", route)
            self.assertEqual(int(headers["Content-Length"]), len(body), route)
            raw = static_assets.read_static_asset(route) or static_assets.read_shared_asset(route)
            self.assertEqual(gzip.decompress(body), raw[0], route)
            # Unstamped, or stamped for another release: never told to keep it.
            for other in (route, f"{route}?v=0000000000000000", f"{route}?v="):
                status, headers, _ = _get(f"{self.base}{other}")
                self.assertEqual(status, 200, other)
                self.assertEqual(headers.get("Cache-Control"), "no-cache", other)
                self.assertNotIn("Content-Encoding", headers, other)
            # Revalidation still answers 304 with no body.
            status, headers, body = _get(f"{self.base}{route}", {"If-None-Match": f'"{version}"'})
            self.assertEqual(status, 304, route)
            self.assertEqual(body, b"", route)
            self.assertEqual(headers.get("Cache-Control"), "no-cache", route)

    def test_first_state_request_and_boot_config_travel_gzipped(self) -> None:
        status, headers, body = _get(f"{self.base}/api/state", {"Accept-Encoding": "gzip"})
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Encoding"), "gzip")
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        state = json.loads(gzip.decompress(body).decode("utf-8"))
        self.assertEqual(len(state["items"]), 7)
        self.assertLess(len(body) * 2, len(json.dumps(state)), "the first payload should at least halve")
        status, headers, plain = _get(f"{self.base}/api/state")
        self.assertNotIn("Content-Encoding", headers)
        self.assertEqual(len(json.loads(plain.decode("utf-8"))["items"]), 7)
        status, headers, body = _get(f"{self.base}/config.js", {"Accept-Encoding": "gzip"})
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        text = gzip.decompress(body) if headers.get("Content-Encoding") == "gzip" else body
        self.assertIn(b"__STEER_BOOT_CONFIG__", text)


class BootFrameContractTests(unittest.TestCase):
    """No layout shift, no decorative motion, and the stale deck says it is updating."""

    def setUp(self) -> None:
        self.html = (STATIC / "index.html").read_text(encoding="utf-8")
        self.css = (STATIC / "css" / "components.css").read_text(encoding="utf-8")
        self.sw = (STATIC / "sw.js").read_text(encoding="utf-8")
        self.boot = (STATIC / "js" / "theme_boot.js").read_text(encoding="utf-8")

    def test_boot_frame_reserves_the_filter_row_and_owner_tags(self) -> None:
        self.assertIn("html[data-boot] .filters:empty { min-height: var(--boot-filters-h, 43px); }", self.css)
        self.assertIn('html[data-boot="tags"] .composer-top { display: flex; }', self.css)
        self.assertIn(
            'html[data-boot="plain"] .boot-skeleton, html[data-boot="tags"] .boot-skeleton { visibility: hidden; }',
            self.css,
        )
        # The slots are only ever sized from two bounded numbers, never from stored markup.
        self.assertIn(r'/^(\d{1,2}),([01])$/.exec(localStorage.getItem(STEER_BOOT_HINT_KEY) || "")', self.boot)
        self.assertIn('root.setAttribute("data-boot"', self.boot)
        # The banner slot is filled by the server, so the first state payload has nothing to push down.
        self.assertIn(static_assets.MODE_BANNER_PLACEHOLDER, self.html)

    def test_skeleton_does_not_animate(self) -> None:
        self.assertNotIn("skel-breathe", self.css)
        skeleton_rules = re.findall(r"[^{}]*(?:skel-|boot-skeleton|data-boot)[^{}]*\{[^}]*\}", self.css)
        self.assertGreater(len(skeleton_rules), 8)
        for rule in skeleton_rules:
            self.assertNotRegex(rule, r"\b(?:animation|transition)\s*:", rule.strip()[:80])

    def test_refresh_mark_is_in_the_header_and_hidden_until_needed(self) -> None:
        self.assertIn('<span class="brand-refresh" id="headerRefresh" hidden>Updating…</span>', self.html)
        self.assertLess(self.html.index('id="headerStatusText"'), self.html.index('id="headerRefresh"'))
        self.assertIn(".brand-refresh { color: var(--muted);", self.css)

    def test_worker_answers_the_shell_before_the_network_first_paths(self) -> None:
        api = self.sw.index('if (pathname.startsWith("/api/"))')
        fast = self.sw.index("const fastKey = fastShellKey(url);")
        slow = self.sw.index("isCacheableShellPath(pathname)) {")
        self.assertLess(api, fast)
        self.assertLess(fast, slow)
        self.assertIn('if (fastKey === "/") e.waitUntil(refreshShell());', self.sw)
        # Activation must not wait on the network: fetches queue behind it.
        activate = self.sw[self.sw.index('self.addEventListener("activate"'):self.sw.index('self.addEventListener("fetch"')]
        self.assertNotIn("refreshShell", activate)
        self.assertNotIn("fetch(", activate)


if __name__ == "__main__":
    unittest.main()
