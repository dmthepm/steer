"""Security HOLD regressions for Reading Mix figures."""
from pathlib import Path
import socket
import tempfile
import unittest
from unittest import mock
from urllib.parse import urlsplit

import reading_mix_fetch as rmf

ROOT = Path(__file__).resolve().parent.parent


def _resolver(host, port, type=0):
    if host != "images.example.org":
        raise socket.gaierror("unknown test host")
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]


class _Response:
    def __init__(self, status, body=b"", location=None):
        self.status, self.body, self.location = status, body, location

    def getheader(self, name, default=None):
        return self.location if name == "Location" else default

    def read(self, amt=None):
        body, self.body = self.body, b""
        return body


class _Connection:
    def __init__(self, respond):
        self.respond, self.resp = respond, None

    def request(self, method, path, headers=None):
        self.resp = self.respond(path)

    def getresponse(self):
        return self.resp

    def close(self):
        pass


class FigureRegressionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state_dir = Path(tmp.name)

    def fetch(self, url, respond, **options):
        return rmf.fetch_url(url, resolver=_resolver, connection_factory=lambda **_: _Connection(respond), **options)

    def test_service_worker_never_caches_api_figures(self):
        # HS503 finding 5 (server half is in test_mix_photos): /api/* is network-only in the worker.
        sw = (ROOT / "static" / "sw.js").read_text()
        start = sw.index('if (pathname.startsWith("/api/"))')
        block = sw[start:sw.index("return;\n  }", start)]
        self.assertNotIn("safeCachePut", block)
        self.assertNotIn(".put(", block)
        self.assertLess(start, sw.index("isCacheableShellPath(pathname)) {"))

    def test_picture_sources_are_bounded_and_consumed_once(self):
        # HS503 finding 6.
        calls = []
        real = rmf._image_source

        def counting(srcset):
            calls.append(srcset)
            return real(srcset)

        html = ("<p>Prose.</p><picture>" + '<source srcset="/a.png 300w">' * 5000 +
                "".join(f'<img src="/i{i}.png">' for i in range(40)) + "</picture>")
        images = []
        with mock.patch.object(rmf, "_image_source", counting):
            rmf.html_to_markdown(html, base_url="https://example.org/story", images=images)
        self.assertLessEqual(len(calls), 8 + 40)  # at most eight sources, read once, plus each img
        self.assertEqual([urlsplit(image["url"]).path for image in images[:2]], ["/a.png", "/i1.png"])

    def test_every_redirect_is_charged_against_the_image_budget(self):
        # HS503 finding 7.
        gets = []

        def respond(path):
            gets.append(path)
            if path.count("-hop") < 2:
                return _Response(302, location=path.replace(".png", "-hop.png"))
            return _Response(200, b"not an image")

        real = rmf.fetch_url

        def fetch_url(url, **options):
            return real(url, resolver=_resolver, connection_factory=lambda **_: _Connection(respond), **options)

        with mock.patch.object(rmf, "fetch_url", fetch_url), mock.patch.object(rmf, "MAX_IMAGE_REQUESTS", 5):
            images = rmf._ImagePass(self.state_dir, rmf.fetch_url)
            for index in range(4):
                self.assertIsNone(images._fetch_image(f"https://images.example.org/f{index}.png"))
        self.assertEqual(len(gets), 5)
        self.assertEqual(images.requests, 5)

    def test_unicode_paths_are_encoded_and_bad_figures_are_skipped(self):
        # HS503 finding 8.
        paths = []

        def respond(path):
            paths.append(path)
            return _Response(200, b"x")

        self.fetch("https://images.example.org/café-图.png?q=ü&r=%41", respond)
        self.assertEqual(paths, ["/caf%C3%A9-%E5%9B%BE.png?q=%C3%BC&r=%41"])
        with self.assertRaisesRegex(rmf.FetchError, "invalid Location"):
            self.fetch("https://images.example.org/a.png", lambda _path: _Response(302, location="http://[::1"))

        def fetcher(url, **_options):
            if "bad" in url:
                raise UnicodeEncodeError("ascii", "é", 0, 1, "ordinal not in range")
            return url, b"x", "image/png"

        images = rmf._ImagePass(self.state_dir, fetcher)
        self.assertIsNone(images._fetch_image("https://images.example.org/bad.png"))
        self.assertIsNone(images._fetch_image("https://images.example.org/good.png"))
        self.assertEqual(images.requests, 2)


if __name__ == "__main__":
    unittest.main()
