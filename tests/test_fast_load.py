"""D441 fast open, server and markup half.

The served shell stamps every asset URL with its content hash (so a stamped URL can be kept for good),
travels gzipped, and names nothing about the installation (the device keeps it and shows it before the
server is asked); the boot frame reserves its space in CSS so the deck lands without a layout shift.
The service-worker and boot-script half is in test_fast_load.mjs.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import deck_pwa  # noqa: E402
import demo_mode  # noqa: E402
import static_assets  # noqa: E402
import steer_config  # noqa: E402

STATIC = ROOT / "static"
CONFIG_STAMP_RE = re.compile(r'<script src="/config\.js\?v=([0-9a-f]{16})"></script>')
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
            first = dict(STAMPED_RE.findall(static_assets.render_shell_html(base_dir=base).decode("utf-8")))
            (base / "js" / "app.js").write_text("let a = 2;", encoding="utf-8")
            html = static_assets.render_shell_html(base_dir=base).decode("utf-8")
            second = dict(STAMPED_RE.findall(html))
            self.assertEqual(first["/static/css/tokens.css"], second["/static/css/tokens.css"])
            self.assertNotEqual(first["/static/js/app.js"], second["/static/js/app.js"])
            # A route outside the allowlist is never given a stamp it could be cached under.
            self.assertIn('<script src="/static/js/not_allowlisted.js"></script>', html)

    def test_the_shell_and_its_boot_config_take_nothing_from_the_installation(self) -> None:
        # Neither takes a config or a banner at all: what they say cannot depend on who runs this Steer.
        html = static_assets.render_shell_html(config_version="0123456789abcdef").decode("utf-8")
        self.assertIn('<div id="modeBanner" class="banner"></div>', html)
        self.assertIn('<div class="quick-tags" id="dumpQuickTags"></div>', html)
        self.assertNotIn('class="qtag"', html)
        self.assertIn('<script src="/config.js?v=0123456789abcdef"></script>', html)
        self.assertEqual(static_assets.boot_config_js(), b'window.__STEER_BOOT_CONFIG__ = {"demo_mode":false};\n')
        self.assertEqual(static_assets.boot_config_js(demo_mode=True), b'window.__STEER_BOOT_CONFIG__ = {"demo_mode":true};\n')
        # The page a signed-in browser is given directly (tests, tools) still carries its workspace tags.
        cfg = {"workspaces": [{"id": "ops", "label": "Ops"}]}
        self.assertIn('data-owner="ops">Ops</button>', static_assets.render_index_html(cfg).decode("utf-8"))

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
        cls._thread.join(timeout=2)
        cls.srv.server_close()
        cls._tmp.cleanup()

    def test_shell_is_gzipped_and_stamped(self) -> None:
        status, headers, body = _get(f"{self.base}/", {"Accept-Encoding": "gzip"})
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Encoding"), "gzip")
        self.assertEqual(headers.get("Vary"), "Accept-Encoding")
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        self.assertEqual(int(headers["Content-Length"]), len(body))
        html = gzip.decompress(body).decode("utf-8")
        self.assertGreater(len(STAMPED_RE.findall(html)), 25)
        self.assertNotIn("Interactive Demo", html, "the mode banner paints from the state answer, not the kept shell")
        self.assertIn('<link rel="modulepreload" href="/shared/steer_core.js?v=', html)
        # A client that does not ask for gzip gets the same shell uncompressed.
        status, headers, plain = _get(f"{self.base}/")
        self.assertEqual(status, 200)
        self.assertNotIn("Content-Encoding", headers)
        self.assertEqual(plain.decode("utf-8"), html)

    def test_a_current_stamp_is_kept_for_good_and_an_unstamped_url_revalidates(self) -> None:
        _, _, plain = _get(f"{self.base}/")
        stamped = dict(STAMPED_RE.findall(plain.decode("utf-8")))
        for route in ("/static/css/components.css", "/static/js/app.js", static_assets.SHELL_CORE_ROUTE):
            version = stamped[route]
            raw = (static_assets.read_static_asset(route) or static_assets.read_shared_asset(route))[0]
            self.assertEqual(hashlib.sha256(raw).hexdigest()[:16], version, "the stamp is the body's own hash")
            status, headers, body = _get(f"{self.base}{route}?v={version}", {"Accept-Encoding": "gzip"})
            self.assertEqual(status, 200, route)
            self.assertEqual(headers.get("Cache-Control"), static_assets.IMMUTABLE_CACHE_CONTROL, route)
            self.assertEqual(headers.get("Content-Encoding"), "gzip", route)
            self.assertEqual(headers.get("Vary"), "Accept-Encoding", route)
            self.assertEqual(int(headers["Content-Length"]), len(body), route)
            self.assertEqual(gzip.decompress(body), raw, route)
            # One strong ETag per representation: the gzip bytes and the identity bytes never share one.
            self.assertEqual(headers.get("ETag"), f'"{version}-gzip"', route)
            status, headers, body = _get(f"{self.base}{route}?v={version}")
            self.assertEqual(headers.get("ETag"), f'"{version}"', route)
            self.assertNotIn("Content-Encoding", headers, route)
            self.assertEqual(body, raw, route)
            # Unstamped: never told to keep it, and revalidation answers 304 for the matching representation only.
            for other in (route, f"{route}?v="):
                status, headers, _ = _get(f"{self.base}{other}")
                self.assertEqual(status, 200, other)
                self.assertEqual(headers.get("Cache-Control"), "no-cache", other)
                self.assertNotIn("Content-Encoding", headers, other)
            for accept, sent, other_variant in (("", f'"{version}"', f'"{version}-gzip"'), ("gzip", f'"{version}-gzip"', f'"{version}"')):
                asking = {"If-None-Match": sent, **({"Accept-Encoding": accept} if accept else {})}
                status, headers, body = _get(f"{self.base}{route}", asking)
                self.assertEqual((status, body), (304, b""), route)
                self.assertEqual(headers.get("ETag"), sent, route)
                self.assertEqual(headers.get("Cache-Control"), "no-cache", route)
                asking["If-None-Match"] = other_variant
                status, _, body = _get(f"{self.base}{route}", asking)
                self.assertEqual(status, 200, f"{route}: a validator for the other representation is not a match")
                self.assertGreater(len(body), 0)

    def test_state_is_never_compressed_and_names_the_session_that_answered(self) -> None:
        for accept in ("gzip", "gzip, deflate, br", ""):
            for route in ("/api/state", "/api/deck"):
                status, headers, body = _get(f"{self.base}{route}", {"Accept-Encoding": accept} if accept else {})
                self.assertEqual(status, 200)
                # Private fields plus text other people submitted: never through a compressor.
                self.assertNotIn("Content-Encoding", headers, f"{route} with Accept-Encoding: {accept!r}")
                self.assertEqual(headers.get("Cache-Control"), "no-store")
                self.assertEqual(len(json.loads(body.decode("utf-8"))["items"]), 7)
                self.assertEqual(headers.get("X-Steer-Session"), self.srv.deck_app.session_id)
        session = self.srv.deck_app.session_id
        token = self.srv.deck_app.token
        self.assertRegex(session, r"^[0-9a-f]{16}$")
        # A keyed digest: it identifies the sign-in without being, or containing, the token.
        self.assertNotIn(session, token)
        self.assertNotIn(token, session)
        self.assertNotEqual(session, hashlib.sha256(token.encode()).hexdigest()[:16])

    def test_ping_names_the_sign_in_and_nothing_else(self) -> None:
        status, headers, body = _get(f"{self.base}/api/ping")
        self.assertEqual((status, json.loads(body)), (200, {}))
        self.assertEqual(headers.get("X-Steer-Session"), self.srv.deck_app.session_id)
        self.assertEqual(headers.get("Cache-Control"), "no-store")

    def test_state_poll_honors_deck_header_and_feed_query_independently(self) -> None:
        url = f"{self.base}/api/state"
        full = json.loads(_get(url)[2])
        deck, feed = full["balance_deck"]["rev"], full["feed_rev"]
        headers = {"X-Steer-Deck-Rev": deck}
        poll = json.loads(_get(f"{url}?feed_rev={feed}", headers)[2])
        self.assertEqual(poll["balance_deck"], {"unchanged": True, "rev": deck})
        self.assertEqual(poll["feed_items"], {"unchanged": True, "rev": feed})
        # feed=0 names the feed and never sends it, whatever revision the page holds; the deck is whole.
        for query in ("feed=0", "feed=0&feed_rev=0000000000000000"):
            light = json.loads(_get(f"{url}?{query}")[2])
            self.assertEqual((light["feed_items"], light["feed_rev"]), ({"unchanged": True, "rev": feed}, feed))
            self.assertEqual([c["code"] for c in light["items"]], [c["code"] for c in full["items"]])
        legacy = json.loads(_get(url, headers)[2])
        self.assertEqual(legacy["feed_items"], full["feed_items"])

    def test_session_id_follows_the_token(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "a.db"
            cfg = steer_config.load_steer_config(use_starter_only=True)
            one = deck_pwa.DeckApp(db_path=db, token="token-one-0123456789", config=cfg)
            same = deck_pwa.DeckApp(db_path=db, token="token-one-0123456789", config=cfg)
            other = deck_pwa.DeckApp(db_path=db, token="token-two-9876543210", config=cfg)
            self.assertEqual(one.session_id, same.session_id, "a restart with the same token is the same session")
            self.assertNotEqual(one.session_id, other.session_id, "a replaced token is another session")

    def test_boot_config_is_stamped_by_content_and_never_kept_by_the_browser(self) -> None:
        _, _, plain = _get(f"{self.base}/")
        html = plain.decode("utf-8")
        stamps = CONFIG_STAMP_RE.findall(html)
        self.assertEqual(len(stamps), 1)
        self.assertNotIn(static_assets.SHELL_CONFIG_TAG, html)
        for url in (f"/config.js?v={stamps[0]}", "/config.js", "/config.js?v=0000000000000000"):
            status, headers, body = _get(f"{self.base}{url}", {"Accept-Encoding": "gzip"})
            self.assertEqual(status, 200, url)
            self.assertEqual(headers.get("Cache-Control"), "no-store", url)
            text = gzip.decompress(body) if headers.get("Content-Encoding") == "gzip" else body
            self.assertEqual(text, b'window.__STEER_BOOT_CONFIG__ = {"demo_mode":true};\n')
            # The stamp in the shell is the hash of exactly these bytes: the worker can check them itself.
            self.assertEqual(hashlib.sha256(text).hexdigest()[:16], stamps[0], url)


class GenericShellTests(unittest.TestCase):
    """The device keeps "/" and /config.js and shows them before the server is asked: they name no one."""

    TOKEN = "generic-shell-token-0123456789"
    PRIVATE = ("Zed Quillfeather", "zq-host-77", "Quillworks", "Featherline", "quillworks", "featherline",
               "zed quillfeather-dump", "Dry run for Quillworks")

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        demo_mode.seed_demo_workspace(root / "demo.db", root / "assets", root / "balance-deck" / "deck.json")
        cfg = json.loads(json.dumps(steer_config.load_steer_config(use_starter_only=True)))
        cfg["owner_name"] = "Zed Quillfeather"
        cfg["host_label"] = "zq-host-77"
        first, second = cfg["workspaces"][0], cfg["workspaces"][1]
        first.update(id="quillworks", label="Quillworks", aliases=["quillworks"])
        second.update(id="featherline", label="Featherline", aliases=["featherline"])
        cfg["local_owner"] = "quillworks"
        self.srv = deck_pwa.run_server(
            host="127.0.0.1", port=0, db_path=root / "demo.db", token=self.TOKEN, dry_run_deliveries=True,
            banner="Dry run for Quillworks", config=cfg,
        )
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self._thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self._thread.join(timeout=2)
        self.srv.server_close()
        self._tmp.cleanup()

    def test_a_signed_in_shell_and_boot_config_name_no_owner_host_workspace_or_banner(self) -> None:
        signed_in = {"Cookie": f"desk_token={self.TOKEN}"}
        status, _, body = _get(f"{self.base}/", signed_in)
        self.assertEqual(status, 200)
        html = body.decode("utf-8")
        stamp = CONFIG_STAMP_RE.findall(html)[0]
        status, _, config_js = _get(f"{self.base}/config.js?v={stamp}", signed_in)
        self.assertEqual(status, 200)
        self.assertEqual(config_js, b'window.__STEER_BOOT_CONFIG__ = {"demo_mode":false};\n')
        for name, text in (("/", html), ("/config.js", config_js.decode("utf-8"))):
            for private in self.PRIVATE:
                self.assertNotIn(private, text, f"{name} names {private!r}")
        self.assertIn('<div id="modeBanner" class="banner"></div>', html)
        self.assertIn('<div class="quick-tags" id="dumpQuickTags"></div>', html)

        # All of it still reaches the page, with the first answer only a signed-in open can get.
        status, _, body = _get(f"{self.base}/api/state", signed_in)
        state = json.loads(body.decode("utf-8"))
        self.assertEqual(state["banner"], "Dry run for Quillworks")
        self.assertEqual(state["config"]["owner_name"], "Zed Quillfeather")
        self.assertEqual(state["config"]["host_label"], "zq-host-77")
        self.assertEqual([ws["label"] for ws in state["config"]["workspaces"][:2]], ["Quillworks", "Featherline"])
        for url in ("/api/state", f"/config.js?v={stamp}"):
            self.assertEqual(_get(f"{self.base}{url}")[0], 401, url)


class MidRolloutTests(unittest.TestCase):
    """A deploy lands between the HTML and the request for a file that HTML names."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        shutil.copytree(STATIC, root / "static")
        shutil.copytree(ROOT / "shared", root / "shared")
        demo_mode.seed_demo_workspace(root / "demo.db", root / "assets", root / "balance-deck" / "deck.json")
        self.static = root / "static"
        self.app = deck_pwa.DeckApp(
            db_path=root / "demo.db",
            demo_mode=True,
            static_dir=self.static,
            config=steer_config.load_steer_config(use_starter_only=True),
        )
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), deck_pwa.make_handler(self.app))
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self._thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self._thread.join(timeout=2)
        self.srv.server_close()
        self.app.close()
        self._tmp.cleanup()

    def test_an_out_of_date_stamp_gets_the_current_file_but_nothing_may_keep_it(self) -> None:
        route = "/static/js/owner_chip.js"
        old_html = _get(f"{self.base}/")[2].decode("utf-8")
        old_stamp = dict(STAMPED_RE.findall(old_html))[route]
        old_body = (self.static / "js" / "owner_chip.js").read_bytes()

        # The deploy.
        new_body = old_body + b"\n// release 2\n"
        (self.static / "js" / "owner_chip.js").write_bytes(new_body)
        new_stamp = hashlib.sha256(new_body).hexdigest()[:16]
        self.assertNotEqual(old_stamp, new_stamp)

        # The page built from the old HTML now asks for the file by its old stamp.
        for accept in ("", "gzip"):
            asking = {"Accept-Encoding": accept} if accept else {}
            status, headers, body = _get(f"{self.base}{route}?v={old_stamp}", asking)
            self.assertEqual(status, 200)
            sent = gzip.decompress(body) if headers.get("Content-Encoding") == "gzip" else body
            self.assertEqual(sent, new_body, "the page still gets a file to run")
            # ...but it is the new file, so nothing may store it under the old name,
            self.assertEqual(headers.get("Cache-Control"), "no-store")
            # its ETag names the bytes actually sent, not the stamp that was asked for,
            self.assertEqual(headers.get("ETag"), f'"{new_stamp}-gzip"' if accept else f'"{new_stamp}"')
            # and its hash does not match the stamp, which is what the service worker checks before keeping it.
            self.assertNotEqual(hashlib.sha256(sent).hexdigest()[:16], old_stamp)
            # A validator can never turn that into "keep what you have".
            for validator in (f'"{old_stamp}"', f'"{new_stamp}"', f'"{new_stamp}-gzip"', "*"):
                status, _, body = _get(f"{self.base}{route}?v={old_stamp}", {**asking, "If-None-Match": validator})
                self.assertEqual(status, 200, validator)
                self.assertGreater(len(body), 0)

        # The next HTML names the new file, and that URL is kept for good.
        new_html = _get(f"{self.base}/")[2].decode("utf-8")
        self.assertEqual(dict(STAMPED_RE.findall(new_html))[route], new_stamp)
        status, headers, body = _get(f"{self.base}{route}?v={new_stamp}")
        self.assertEqual(headers.get("Cache-Control"), static_assets.IMMUTABLE_CACHE_CONTROL)
        self.assertEqual(body, new_body)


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
        # The owner tags paint from the state answer; the row they sit in is held open by its 30px button.
        self.assertRegex(self.css, r"\.expand-btn \{\s*min-width: 30px; height: 30px;")
        top = self.html[self.html.index('<div class="composer-top">'):self.html.index('<div class="composer-attach-bar"')]
        self.assertIn('id="dumpQuickTags"></div>', top)
        self.assertIn('class="expand-btn"', top)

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
        # Activation must not wait on the network: fetches queue behind it.
        activate = self.sw[self.sw.index('self.addEventListener("activate"'):self.sw.index('self.addEventListener("fetch"')]
        self.assertNotIn("refreshShell", activate)
        self.assertNotIn("fetch(", activate)

    def test_worker_writes_the_shell_in_one_place_after_checking_every_file(self) -> None:
        # "/" is written by exactly one statement, inside the background check, after the manifest is verified.
        writes = re.findall(r'safeCachePut\(SHELL_CACHE, "/", [^)]*\)', self.sw)
        self.assertEqual(len(writes), 1)
        refresh = self.sw[self.sw.index("async function _refreshShellOnce()"):self.sw.index("function refreshShell()")]
        self.assertIn(writes[0], refresh)
        self.assertLess(refresh.index('outcomes.some(outcome => outcome !== "stored")'), refresh.index(writes[0]))
        # Every other write under a stamp comes after the body-identity check, in both places that make one.
        fast = self.sw[self.sw.index("async function bodyMatchesStamp"):self.sw.index("async function storedShellRev")]
        self.assertIn('crypto.subtle.digest("SHA-256"', fast)
        self.assertEqual(fast.count("safeCachePut("), 2)
        verified = fast[fast.index("async function storeVerified"):fast.index("let shellStale")]
        answer = fast[fast.index("function respondFromShell"):fast.index("e.respondWith(answered)")]
        for part in (verified, answer):
            self.assertLess(part.index("bodyMatchesStamp(res, key)"), part.index("safeCachePut("))
        # And the page is never handed a body its stamp does not name: the refusal comes before any `return res`
        # for a stamped file. Only a whole 200 is ever verified: a 206, another 2xx or an opaque answer is refused
        # by the same line, and the only answers passed through unverified are "/" and readable errors.
        check = answer.index("if (!isCacheableResponse(res) || !(await bodyMatchesStamp(res, key))) {")
        self.assertIn("res.status === 200", self.sw[self.sw.index("function isCacheableResponse"):self.sw.index("async function shellCacheMatch")])
        self.assertLess(answer.index('if (key === "/" || (res && res.status >= 400)) return res;'), check)
        self.assertLess(check, answer.index("status: 409"))
        self.assertLess(answer.index("status: 409"), answer.rindex("return res;"))
        self.assertEqual(answer[check:].count("return res;"), 1)
        # The worker never moves a page after a refusal: it tells it, and the page decides.
        recover = self.sw[self.sw.index("function respondFromShell"):self.sw.index("async function storedShellRev")]
        self.assertNotIn(".navigate(", recover)
        self.assertIn('client.postMessage({ type: "steer-shell-stale", shell: await storedShellRev() })', recover)

    def test_a_sign_out_blanks_every_surface_with_one_rule(self) -> None:
        self.assertIn("html[data-signed-out] body > :not(#signedOut) { display: none !important; }", self.css)
        self.assertRegex(
            self.html,
            r'<div class="empty boot-error signed-out" id="signedOut" role="alert" hidden>\s*'
            r'<div class="empty-kicker">Signed out</div>\s*<p class="boot-error-body">[^<]+</p>\s*'
            r'<a class="boot-error-btn" href="/">Sign in</a>\s*</div>',
        )
        # The line is a direct child of <body>, so the rule above can never hide it.
        self.assertRegex(self.html, r'\n  <div class="empty boot-error signed-out" id="signedOut"')
        offline = (STATIC / "js" / "offline.js").read_text(encoding="utf-8")
        purge = offline[offline.index("async function purgeOfflineDataOnAuthFailure()"):]
        purge = "\n".join(line for line in purge[:purge.index("\n}\n")].splitlines() if not line.strip().startswith("//"))
        # The blanking runs synchronously, before the purge awaits anything.
        self.assertLess(purge.index("onAuthRevoked();"), purge.index("await "))


class ShutdownLifecycleTests(unittest.TestCase):
    """Closing a server or DeckApp waits for background pulse/app threads so teardown never races disk cleanup."""

    def test_server_close_waits_for_background_pulse_refresh_before_tempdir_cleanup(self) -> None:
        from unittest import mock
        import system_status

        started = threading.Event()
        release = threading.Event()
        finished = threading.Event()

        def slow_collect(cache_key, *, allow_bg_refresh=True):
            started.set()
            release.wait(timeout=2.0)
            db_path = cache_key[0]
            # Simulate a WAL/SHM touch during refresh right before completing.
            (db_path.parent / "pulse-touch.tmp").write_text("ok", encoding="utf-8")
            finished.set()
            return {"pulse": []}

        with mock.patch.object(system_status, "_CACHE", {"at": 0.0, "data": None}), \
             mock.patch.object(system_status, "_collect_system_snapshot", side_effect=slow_collect):
            td = tempfile.TemporaryDirectory()
            root = Path(td.name)
            db_path = root / "desk.db"
            srv = deck_pwa.run_server(
                host="127.0.0.1", port=0, db_path=db_path, token="shutdown-tok-0123456789",
                dry_run_deliveries=True, config=steer_config.load_steer_config(use_starter_only=True),
            )
            srv.deck_app.get_state()
            self.assertTrue(started.wait(timeout=2.0), "background pulse refresh did not start")

            # Release the refresh shortly after server_close() begins waiting.
            releaser = threading.Timer(0.05, release.set)
            releaser.start()
            try:
                srv.server_close()
            finally:
                releaser.cancel()

            self.assertTrue(finished.is_set(), "server_close() returned before background pulse refresh exited")
            self.assertTrue(srv.deck_app._closed)
            # Closing is idempotent and blocks any new background jobs after shutdown.
            ran = []
            srv.deck_app._kick_background("post-close", lambda: ran.append(True))
            srv.deck_app.close()
            self.assertEqual(ran, [])
            td.cleanup()

    def test_close_serializes_with_in_flight_get_state_pulse_admission(self) -> None:
        from unittest import mock
        import system_status

        in_admission = threading.Event()
        proceed_admission = threading.Event()
        refresh_started = threading.Event()
        release_refresh = threading.Event()
        refresh_finished = threading.Event()
        real_get_cached_pulse = system_status.get_cached_pulse
        admitted_calls: list[Path] = []

        def slow_collect(cache_key, *, allow_bg_refresh=True):
            refresh_started.set()
            release_refresh.wait(timeout=2.0)
            refresh_finished.set()
            return {"pulse": []}

        def hooked_get_cached_pulse(db_path, *, probe_agents=True):
            admitted_calls.append(db_path)
            in_admission.set()
            proceed_admission.wait(timeout=2.0)
            return real_get_cached_pulse(db_path, probe_agents=probe_agents)

        with mock.patch.object(system_status, "_CACHE", {"at": 0.0, "data": None}), \
             mock.patch.object(system_status, "_collect_system_snapshot", side_effect=slow_collect), \
             mock.patch.object(system_status, "get_cached_pulse", side_effect=hooked_get_cached_pulse):
            td = tempfile.TemporaryDirectory()
            self.addCleanup(td.cleanup)
            app = deck_pwa.DeckApp(
                db_path=Path(td.name) / "desk.db",
                token="overlap-tok-0123456789",
                dry_run_deliveries=True,
                config=steer_config.load_steer_config(use_starter_only=True),
            )
            state_done = threading.Event()
            close_done = threading.Event()

            def call_state() -> None:
                app.get_state()
                state_done.set()

            def call_close() -> None:
                app.close()
                close_done.set()

            t_state = threading.Thread(target=call_state, daemon=True)
            t_state.start()
            self.assertTrue(in_admission.wait(timeout=2.0), "get_state did not enter pulse admission")

            # Start close() while get_state() is paused inside pulse admission: close() must wait for admission
            # and then wait for the spawned desk-pulse-refresh thread before returning.
            t_close = threading.Thread(target=call_close, daemon=True)
            t_close.start()
            self.assertFalse(close_done.wait(timeout=0.05), "close() returned while get_state() was admitting a refresh")

            proceed_admission.set()
            self.assertTrue(refresh_started.wait(timeout=2.0), "background pulse refresh did not start")
            self.assertFalse(close_done.wait(timeout=0.05), "close() returned before admitted refresh finished")

            release_refresh.set()
            self.assertTrue(close_done.wait(timeout=2.0), "close() did not return after refresh finished")
            self.assertTrue(refresh_finished.is_set())
            self.assertTrue(state_done.wait(timeout=2.0))
            self.assertEqual(len(admitted_calls), 1)

            # Any get_state() arriving after close() never admits a new refresh.
            self.assertEqual(app.get_state()["pulse"], [])
            self.assertEqual(len(admitted_calls), 1)


if __name__ == "__main__":
    unittest.main()
