#!/usr/bin/env python3
"""Offline unit tests for reading_mix_fetch.py (zero live network calls)."""

from __future__ import annotations

import contextlib
import datetime as dt
import http.client
import io
import json
import os
import socket
import stat
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from pathlib import Path
from typing import Any, Dict, List, Tuple

import balance_deck
import desk_d
import mix_photos
import reading_images
import reading_mix_fetch as rmf


def _ipv4(*octets: int) -> str:
    return ".".join(str(o) for o in octets)


def _fake_resolver(ip_map: Dict[str, List[Tuple[int, str]]]):
    def _resolve(host: str, port: int, type: int = 0):
        key = host.lower()
        if key not in ip_map:
            raise socket.gaierror(f"unknown test host {host}")
        out = []
        for fam, ip in ip_map[key]:
            sockaddr = (ip, port) if fam == socket.AF_INET else (ip, port, 0, 0)
            out.append((fam, socket.SOCK_STREAM, 6, "", sockaddr))
        return out
    return _resolve


class _FakeResponse:
    def __init__(self, status: int, body: bytes = b"", headers: Dict[str, str] | None = None) -> None:
        self.status = status
        self._bio = io.BytesIO(body)
        self._headers = {k.lower(): v for k, v in (headers or {}).items()}

    def getheader(self, name: str, default: Any = None) -> Any:
        return self._headers.get(name.lower(), default)

    def read(self, amt: int | None = None) -> bytes:
        return self._bio.read() if amt is None else self._bio.read(amt)


class _FakeConnection:
    def __init__(self, responder) -> None:
        self._responder = responder
        self._resp = None

    def request(self, method: str, path: str, headers: Dict[str, str] | None = None) -> None:
        self._resp = self._responder(method, path, headers or {})

    def getresponse(self):
        return self._resp

    def close(self) -> None:
        pass


RSS_SAMPLE = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
  <channel>
    <title>Systems Notes</title>
    <link>https://systems.example.org/</link>
    <item>
      <title>Deterministic SQLite WAL checkpoints</title>
      <link>https://systems.example.org/posts/sqlite-wal</link>
      <pubDate>Tue, 08 Dec 2026 16:00:00 GMT</pubDate>
      <description>Short summary only.</description>
    </item>
    <item>
      <title>Crypto hype coin announcement</title>
      <link>https://systems.example.org/posts/crypto-spam</link>
      <pubDate>Tue, 08 Dec 2026 15:00:00 GMT</pubDate>
      <description>Hype piece that taste.md should skip.</description>
    </item>
  </channel>
</rss>
"""

FULL_INLINE_BODY = (
    "<p>" + ("Design craft rewards small, calm tools that respect human attention and stay fast. " * 26) + "</p>"
    "<h2>Core principle</h2>"
    "<blockquote>Clear hierarchy beats loud chrome every single time.</blockquote>"
    "<ul><li>One primary action</li><li>Zero noise</li></ul>"
)

ATOM_SAMPLE = f"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Craft Essays</title>
  <entry>
    <title>Why small tools endure</title>
    <link rel="alternate" href="https://craft.example.org/small-tools"/>
    <published>2026-12-08T17:30:00Z</published>
    <content type="html"><![CDATA[{FULL_INLINE_BODY}]]></content>
  </entry>
</feed>
""".encode("utf-8")

ARTICLE_HTML_SAMPLE = b"""<!doctype html>
<html>
  <head>
    <style>body { color: red; }</style>
    <script>alert("xss")</script>
  </head>
  <body>
    <header><nav><a href="/">Home</a> <a href="/about">About</a></nav></header>
    <article>
      <h2>How WAL mode keeps readers non-blocking</h2>
      <p>SQLite WAL separates writers from readers so UI polls never stall on background updates.</p>
      <p>LONG_ARTICLE_BODY</p>
      <blockquote>Keep write transactions tight and readers stay predictable.</blockquote>
      <ul>
        <li>Use <a href="https://sqlite.org/wal.html">official WAL docs</a> for tuning.</li>
        <li>Drop <a href="javascript:alert(1)">unsafe script links</a> cleanly.</li>
      </ul>
      <pre><code>PRAGMA journal_mode=WAL;</code></pre>
      <iframe src="https://ads.example.org/frame"></iframe>
      <svg><path d="M0 0"/></svg>
    </article>
    <footer>Copyright footer nav</footer>
  </body>
</html>
""".replace(b"LONG_ARTICLE_BODY", b"Readers hold their snapshots while the writer commits to the log. " * 28)


class ReadingMixFetchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="steer-rmix-fetch-")
        self.root = Path(self.tmp.name).resolve()
        self.cfg_dir = self.root / "config"
        self.state_dir = self.root / "state"
        self.cfg_dir.mkdir(mode=0o700)
        self.state_dir.mkdir(mode=0o700)
        self.now = dt.datetime(2026, 12, 8, 20, 0, tzinfo=dt.timezone.utc)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _write_cfg(self, name: str, text: str, mode: int = 0o600) -> Path:
        p = self.cfg_dir / name
        p.write_text(text, encoding="utf-8")
        os.chmod(p, mode)
        return p

    def test_ssrf_guard_blocks_all_non_public_ips_bad_urls_and_private_redirects(self) -> None:
        blocked_ips = [
            _ipv4(127, 0, 0, 1),
            _ipv4(10, 0, 0, 5),
            _ipv4(192, 168, 1, 1),
            _ipv4(172, 16, 0, 1),
            _ipv4(169, 254, 169, 254),
            _ipv4(100, 64, 0, 1),
            _ipv4(100, 100, 100, 200),
            _ipv4(0, 0, 0, 0),
            _ipv4(224, 0, 0, 1),
            "::1",
            "fc00::1",
            "fe80::1",
            f"::ffff:{_ipv4(127, 0, 0, 1)}",
            f"::ffff:{_ipv4(100, 64, 0, 1)}",
            f"::ffff:0:{_ipv4(127, 0, 0, 1)}",
            f"64:ff9b::{_ipv4(127, 0, 0, 1)}",
            f"64:ff9b:1::{_ipv4(10, 0, 0, 1)}",
            "2002:7f00:0001::1",
            "2001:0000::1",
            "100::1",
            "2001:db8::1",
            "2001:10::1",
            "2001:20::1",
            _ipv4(198, 18, 0, 1),
        ]
        for bad_ip in blocked_ips:
            with self.assertRaises(rmf.SSRFBlockedError, msg=f"expected block for {bad_ip}"):
                rmf.validate_public_ip(bad_ip)

        self.assertEqual(rmf.validate_public_ip(_ipv4(93, 184, 216, 34)), _ipv4(93, 184, 216, 34))
        self.assertEqual(
            rmf.validate_public_ip("2606:2800:220:1:248:1893:25c8:1946"),
            "2606:2800:220:1:248:1893:25c8:1946",
        )

        # Split-horizon DNS (1 public + 1 private) must fail closed
        split_resolver = _fake_resolver({
            "split.example.org": [
                (socket.AF_INET, _ipv4(93, 184, 216, 34)),
                (socket.AF_INET, _ipv4(10, 0, 0, 5)),
            ],
        })
        with self.assertRaises(rmf.SSRFBlockedError):
            rmf.resolve_and_validate_url("https://split.example.org/feed.xml", resolver=split_resolver)

        # Bad URL syntax (raw backslash, %5C, malformed ports, userinfo) rejected before DNS
        userinfo_url = "https://user:pass" + "@" + "example.org/rss"
        for bad_url in (
            "https://example.org\\evil.com/rss",
            "https://example.org/a%5Cb",
            "https://example.org:99999/rss",
            "https://example.org:0/rss",
            "https://example.org:/rss",
            "https://example.org:abc/rss",
            userinfo_url,
            "file:///etc/passwd",
        ):
            with self.assertRaises(rmf.SSRFBlockedError, msg=f"expected block for {bad_url}"):
                rmf.resolve_and_validate_url(bad_url, resolver=split_resolver)

        # Redirect from public host to private/CGNAT host MUST be blocked on hop 2
        pub_ip = _ipv4(93, 184, 216, 34)
        cgnat_ip = _ipv4(100, 64, 0, 1)
        redir_resolver = _fake_resolver({
            "pub.example.org": [(socket.AF_INET, pub_ip)],
            "internal.example.org": [(socket.AF_INET, cgnat_ip)],
        })
        pinned_seen: List[str] = []

        def _conn_factory(*, host, pinned_ip, **kwargs):
            pinned_seen.append(pinned_ip)
            return _FakeConnection(lambda _m, _p, _h: _FakeResponse(302, headers={"Location": "https://internal.example.org/secret"}))

        with self.assertRaises(rmf.SSRFBlockedError):
            rmf.fetch_url(
                "https://pub.example.org/feed.xml",
                resolver=redir_resolver,
                connection_factory=_conn_factory,
            )
        self.assertEqual(pinned_seen, [pub_ip])

        # Exceeding max_redirects fails closed; oversized response fails closed
        loop_resolver = _fake_resolver({"loop.example.org": [(socket.AF_INET, pub_ip)]})
        with self.assertRaises(rmf.FetchError):
            rmf.fetch_url(
                "https://loop.example.org/a",
                max_redirects=2,
                resolver=loop_resolver,
                connection_factory=lambda **kw: _FakeConnection(lambda _m, _p, _h: _FakeResponse(302, headers={"Location": "/a"})),
            )
        with self.assertRaises(rmf.FetchError):
            rmf.fetch_url(
                "https://loop.example.org/big",
                max_bytes=64,
                resolver=loop_resolver,
                connection_factory=lambda **kw: _FakeConnection(lambda _m, _p, _h: _FakeResponse(200, body=b"x" * 128)),
            )

    def test_html_to_markdown_strips_unsafe_elements_and_preserves_structure(self) -> None:
        md = rmf.html_to_markdown(ARTICLE_HTML_SAMPLE.decode("utf-8"), base_url="https://systems.example.org/", prefer_article=True)
        self.assertIn("## How WAL mode keeps readers non-blocking", md)
        self.assertIn("> Keep write transactions tight", md)
        self.assertIn("[official WAL docs](https://sqlite.org/wal.html)", md)
        self.assertIn("PRAGMA journal_mode=WAL;", md)
        self.assertIn("unsafe script links", md)
        for forbidden in ("alert(", "color: red", "Copyright footer nav", "Home", "javascript:", "ads.example.org", "<script", "<iframe", "<svg"):
            self.assertNotIn(forbidden, md)

        # XXE / DOCTYPE declaration in feed XML rejected fail-closed
        xxe = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe "boom">]><rss><channel></channel></rss>'
        with self.assertRaises(rmf.FetchError):
            rmf.parse_feed_xml(xxe, source_key="bad", source_label="Bad")

    def test_rss_and_atom_round_trip_with_balance_deck_and_0600_permissions(self) -> None:
        self._write_cfg(
            "sources.toml",
            """
[pinned]
systems_notes = "https://systems.example.org/rss.xml"
craft_essays = "https://craft.example.org/atom.xml"
""",
        )
        self._write_cfg(
            "taste.md",
            """
# Reading Taste
## Core Interests
- SQLite systems engineering and calm tools
## Topics to Skip
- Crypto hype
""",
        )
        fetched_urls: List[str] = []

        def _fake_fetch(url: str, *, max_bytes: int = rmf.FEED_MAX_BYTES):
            fetched_urls.append(url)
            if url == "https://systems.example.org/rss.xml":
                return url, RSS_SAMPLE, "application/rss+xml"
            if url == "https://craft.example.org/atom.xml":
                return url, ATOM_SAMPLE, "application/atom+xml"
            if url == "https://systems.example.org/posts/sqlite-wal":
                return url, ARTICLE_HTML_SAMPLE, "text/html"
            raise AssertionError(f"unexpected URL fetch: {url}")

        res = rmf.run_fetch(
            config_dir=self.cfg_dir,
            state_dir=self.state_dir,
            fetch_articles=True,
            now=self.now,
            fetcher=_fake_fetch,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["sources_checked"], 2)
        # Only the short RSS summary fetched its article page; full inline Atom post skipped article fetch
        self.assertIn("https://systems.example.org/posts/sqlite-wal", fetched_urls)
        self.assertNotIn("https://craft.example.org/small-tools", fetched_urls)

        out_path = self.state_dir / "feed_items.json"
        self.assertEqual(stat.S_IMODE(out_path.stat().st_mode), 0o600)

        # Must pass balance_deck.load_feed_items() 100% cleanly!
        loaded = balance_deck.load_feed_items(out_path)
        self.assertEqual(len(loaded), 2)
        titles = {it["title"] for it in loaded}
        self.assertIn("Deterministic SQLite WAL checkpoints", titles)
        self.assertIn("Why small tools endure", titles)
        # Crypto hype item skipped by taste.md
        self.assertNotIn("Crypto hype coin announcement", titles)
        wal_item = next(it for it in loaded if "WAL" in it["title"])
        self.assertIn("## How WAL mode keeps readers non-blocking", wal_item["body_md"])
        self.assertGreaterEqual(wal_item["read_min"], 1)
        self.assertEqual(wal_item["tier"], "pinned")
        self.assertEqual(wal_item["via"], "")

    def test_html_preserves_every_quoted_paragraph_and_nested_depth(self) -> None:
        md = rmf.html_to_markdown(
            '<p>Intro.</p><blockquote><p>First excerpt.</p><p>Second excerpt.<br>Next line.</p>'
            '<blockquote><p>Nested excerpt.</p><p>Nested again.</p></blockquote>'
            '<p>Outer again.</p></blockquote><p>Commentary.</p>'
        )
        for line in ('> First excerpt.', '> Second excerpt.', '> Next line.',
                     '> > Nested excerpt.', '> > Nested again.', '> Outer again.'):
            self.assertIn(line, [part.rstrip() for part in md.splitlines()])
        self.assertIn('> First excerpt.\n>\n> Second excerpt.', md)
        self.assertTrue(md.endswith('Commentary.'))
        self.assertFalse(md.splitlines()[-1].startswith('>'))

    def test_html_constructs_lists_emphasis_figures_links_and_preformatted_code(self) -> None:
        md = rmf.html_to_markdown(
            '<h1>One</h1><h2>Two</h2><h3>Three</h3><h4>Four</h4>'
            '<p><strong>Bold</strong> <b>Also bold</b> <em>Italic</em> <i>Also italic</i> '
            '<code>x &lt; y</code><br>New line</p><hr>'
            '<ul><li><p>First bullet</p></li><li>Second bullet</li></ul>'
            '<ol start="3"><li>Third</li><li>Fourth</li></ol>'
            '<figure><figcaption>Figure caption.</figcaption></figure>'
            '<pre><code>if x &lt; y:\n\n    print("```")\n</code></pre>'
            '<a href="/report">Report</a> <a href="javascript:alert(1)">Unsafe</a>'
            '<input><p>Still visible.</p>', base_url='https://example.com/story'
        )
        for text in ('# One', '## Two', '### Three', '#### Four', '**Bold** **Also bold**',
                     '*Italic* *Also italic*', '`x < y`', '\nNew line', '\n---\n',
                     '- First bullet', '- Second bullet', '3. Third', '4. Fourth',
                     'Figure caption.', '````\nif x < y:\n\n    print("```")\n````',
                     '[Report](https://example.com/report)', 'Unsafe', 'Still visible.'):
            self.assertIn(text, md)
        self.assertNotIn('javascript:', md)

    def test_inline_html_whitespace_links_code_and_entities(self) -> None:
        md = rmf.html_to_markdown(
            '<p><strong> \n <a href="/story?q=1&amp;b=2">Title &amp; More</a> \t </strong> '
            'and <em> italic <a href="/about">link</a> </em> end.</p>'
            '<h3><a href="/section">Section</a></h3>'
            '<p><strong><code>x &lt; y</code></strong> '
            '<a href="/code"><strong> bold </strong></a></p>',
            base_url='https://example.com/'
        )
        self.assertIn('**[Title & More](https://example.com/story?q=1&b=2)**', md)
        self.assertIn('*italic [link](https://example.com/about)*', md)
        self.assertIn('### [Section](https://example.com/section)', md)
        self.assertIn('**`x < y`**', md)
        self.assertIn('[**bold**](https://example.com/code)', md)
        self.assertNotIn('&amp;', md)
        self.assertEqual(rmf.html_to_markdown('<p><strong>Unclosed text'), '**Unclosed text**')
        self.assertEqual(rmf.html_to_markdown('<p><em>  emphasized  </em>tail'), '*emphasized* tail')
        self.assertEqual(rmf.html_to_markdown('<p>before<strong> </strong>after <em> </em>end</p>'), 'before after  end')

    @unittest.skipUnless(mix_photos._HAS_PIL, "Pillow absent")
    def test_article_figures_are_filtered_paired_and_kept_with_the_article(self) -> None:
        self._write_cfg("sources.toml", '[pinned]\nnotes="https://example.org/rss"\n')
        omitted = (
            '<img src="data:image/png;base64,abc"><img src="/rule.svg"><img src="/small.png" width="1" height="1">'
            '<img src="/avatar.png" class="author-avatar"><img src="https://pixel.example.org/p.gif">'
            '<aside><img src="/sidebar.png"></aside>'
        )
        article = (
            '<p>Prose belongs in the article and the word count.</p>' + omitted +
            '<figure><figcaption>First <em>diagram</em> in context.</figcaption>'
            '<a href="/destination"><picture><source srcset="/small-version.png 300w, /large.png 1600w, /too-big.png 1700w">'
            '<img src="/fallback.png" alt="A diagram"></picture></a></figure>'
            '<figure><img src="/wrong.png"><figcaption>Drop this caption.</figcaption></figure>'
            '<figure><img src="/slow.png"><figcaption>Drop this one too.</figcaption></figure>' +
            "".join(f'<figure><img src="/number-{i}.png"><figcaption>Caption {i}</figcaption></figure>' for i in range(9))
        )

        def feed(entries):
            stories = "".join(
                f'<item><title>{title}</title><link>https://example.org/{slug}</link>'
                f'<description><![CDATA[{body}]]></description></item>' for title, slug, body in entries
            )
            return f"<rss><channel>{stories}</channel></rss>".encode()

        rss = feed([("Article figures", "story", article), ("Shared figure", "shared", '<p>More article prose here.</p><img src="/large.png">')])
        requested = []
        def fetch(url, **options):
            if url.endswith("/rss"):
                return url, rss, "application/rss+xml"
            requested.append(url.rsplit("/", 1)[-1])
            self.assertEqual(options["max_bytes"], reading_images.MAX_BYTES)
            self.assertLessEqual(options["timeout"], 8)
            if url.endswith("/wrong.png"):
                return url, b"<html>Not an image</html>", "image/png"
            if url.endswith("/slow.png"):
                raise rmf.FetchError("request deadline exceeded")
            number = 0 if url.endswith("/large.png") else int(url.split("number-")[-1].split(".")[0]) + 1
            image = mix_photos.Image.new("RGB", (1800, 400), (number, number * 17, 120))
            exif = mix_photos.Image.Exif()
            exif[34853] = {1: "N", 2: (1, 2, 3)}
            raw = io.BytesIO()
            image.save(raw, "JPEG", exif=exif, xmp=b"<xmp>metadata</xmp>")
            return url, raw.getvalue(), "image/jpeg"

        common = dict(config_dir=self.cfg_dir, state_dir=self.state_dir, now=self.now, fetcher=fetch,
                      fetch_articles=False, min_words=1)
        result = rmf.run_fetch(**common)
        self.assertEqual(result["image_fetches"], 0)
        self.assertEqual(requested, [])
        self.assertFalse((self.state_dir / "reading_images").exists())
        # Start a fresh stash for the opt-in run. Cached articles are never backfilled.
        result = rmf.run_fetch(**common, fetch_images=True)
        self.assertEqual(result["image_fetches"], 0)
        (self.state_dir / "feed_items.json").unlink()
        result = rmf.run_fetch(**common, fetch_images=True)
        self.assertEqual(result["image_fetches"], 8)
        self.assertCountEqual(requested, ["large.png", "wrong.png", "slow.png", *[f"number-{i}.png" for i in range(5)]])
        items = balance_deck.read_feed_items(self.state_dir / "feed_items.json")
        story = next(item for item in items if item["title"] == "Article figures")
        self.assertEqual(len(story["images"]), 6)
        first = story["images"][0]
        self.assertEqual(first["caption"], "First diagram in context.")
        self.assertIn(f"![A diagram](rimg:{first['id']})", story["body_md"])
        self.assertNotIn("caption", story["body_md"])
        self.assertEqual(rmf._markdown_to_plain(story["body_md"]), "Prose belongs in the article and the word count.")
        data, _ = reading_images.read_image(self.state_dir, first["id"])
        with mix_photos.Image.open(io.BytesIO(data)) as decoded:
            self.assertFalse(decoded.getexif())
            self.assertNotIn("xmp", decoded.info)
            self.assertLessEqual(max(decoded.size), 1600)
        rss = feed([("Shared figure", "shared", "<p>More article prose here.</p>")])
        result = rmf.run_fetch(**common)
        self.assertEqual(result["image_fetches"], 0)
        self.assertEqual(len(list((self.state_dir / "reading_images").glob("*"))), 1)
        self.assertIsNotNone(reading_images.read_image(self.state_dir, first["id"]))
        rss = feed([])
        rmf.run_fetch(**common)
        self.assertIsNone(reading_images.read_image(self.state_dir, first["id"]))

    @unittest.skipUnless(mix_photos._HAS_PIL, "Pillow absent")
    def test_overlapping_refresh_never_keeps_a_figure_another_refresh_collected(self) -> None:
        self._write_cfg("sources.toml", '[pinned]\nnotes="https://example.org/rss"\n')
        rss = (b'<rss><channel><item><title>Figure story</title><link>https://example.org/story</link>'
               b'<description><![CDATA[<p>Prose for the article.</p><img src="/figure.png">]]></description>'
               b'</item></channel></rss>')
        raw = io.BytesIO()
        mix_photos.Image.new("RGB", (640, 320), (40, 90, 160)).save(raw, "PNG")
        b_reading, release_b, a_at_lock = threading.Event(), threading.Event(), threading.Event()

        def fetch(url, **options):
            if url.endswith("/rss"):
                if threading.current_thread().name == "refresh-b":
                    b_reading.set()
                    release_b.wait(10)
                return url, rss, "application/rss+xml"
            return url, raw.getvalue(), "image/png"

        common = dict(config_dir=self.cfg_dir, state_dir=self.state_dir, now=self.now, fetcher=fetch,
                      fetch_articles=False, fetch_images=True, min_words=1)
        rmf.run_fetch(**common)
        [story] = balance_deck.read_feed_items(self.state_dir / "feed_items.json")
        self.assertEqual(len(story["images"]), 1)

        real_flock = rmf.fcntl.flock
        def flock(fd, op):
            if threading.current_thread().name == "refresh-a":
                a_at_lock.set()
            return real_flock(fd, op)
        errors = []
        def run():
            try:
                rmf.run_fetch(**common)
            except Exception as exc:  # pragma: no cover - surfaced below
                errors.append(exc)
        refresh_a = threading.Thread(target=run, name="refresh-a")
        refresh_b = threading.Thread(target=run, name="refresh-b")
        with patch.object(rmf.fcntl, "flock", flock):
            refresh_b.start()
            self.assertTrue(b_reading.wait(5))
            # While refresh B is fetching, the reader downvotes the story and refresh A runs.
            d = desk_d.DeskDaemon(db_path=self.state_dir / "desk.db", now_fn=lambda: self.now)
            try:
                d.record_feed_vote(item_id=story["id"], kind="news", vote="down")
            finally:
                d.close()
            refresh_a.start()
            self.assertTrue(a_at_lock.wait(5))
            refresh_a.join(1)
            release_b.set()
            refresh_b.join(10)
            refresh_a.join(10)
        self.assertEqual(errors, [])
        self.assertFalse(refresh_a.is_alive() or refresh_b.is_alive())
        for item in balance_deck.read_feed_items(self.state_dir / "feed_items.json"):
            for image in item["images"]:
                self.assertIsNotNone(reading_images.read_image(self.state_dir, image["id"]),
                                     f"{item['title']} names a figure another refresh collected")

    def test_image_transport_enforces_redirect_ip_size_timeout_and_privacy(self) -> None:
        host = "images.example.org"
        private_host = "internal.example.org"
        resolver = _fake_resolver({
            host: [(socket.AF_INET, _ipv4(93, 184, 216, 34))],
            private_host: [(socket.AF_INET, _ipv4(127, 0, 0, 1))],
        })
        url = f"https://{host}/figure.png"
        for response, error, message in (
            (_FakeResponse(302, headers={"Location": "/figure.png"}), rmf.FetchError, "exceeded 3 redirects"),
            (_FakeResponse(302, headers={"Location": f"https://{private_host}/figure.png"}), rmf.SSRFBlockedError, ""),
            (_FakeResponse(302, headers={"Location": "/pixel.png"}), rmf.FetchError, "unsuitable reading image URL"),
            (_FakeResponse(200, b"x" * (reading_images.MAX_BYTES + 1)), rmf.FetchError, "response exceeded"),
        ):
            def respond(method, path, headers):
                self.assertNotIn("Referer", headers)
                self.assertNotIn("Cookie", headers)
                return response
            with self.assertRaisesRegex(error, message):
                rmf.fetch_url(url, image_request=True, max_bytes=reading_images.MAX_BYTES,
                              resolver=resolver, connection_factory=lambda **kw: _FakeConnection(respond))
        def timeout(*args):
            raise TimeoutError
        with self.assertRaisesRegex(rmf.FetchError, "deadline"):
            rmf.fetch_url(url, image_request=True, resolver=resolver,
                          connection_factory=lambda **kw: _FakeConnection(timeout))

    def test_image_pass_budgets_requests_and_bytes(self) -> None:
        self._write_cfg("sources.toml", '[pinned]\nnotes="https://example.org/rss"\n')
        stories = "".join(
            f'<item><title>Article {i}</title><link>https://example.org/story-{i}</link>'
            '<description><![CDATA[<p>Some prose for the article.</p>' +
            "".join(f'<img src="/figure-{i}-{j}.png">' for j in range(25)) + ']]></description></item>'
            for i in range(3)
        )
        def fetch(url, **options):
            if url.endswith("/rss"):
                return url, f"<rss><channel>{stories}</channel></rss>".encode(), "application/rss+xml"
            return url, b"x" * body_size, "application/octet-stream"

        options = dict(config_dir=self.cfg_dir, state_dir=self.state_dir, now=self.now, fetcher=fetch,
                       fetch_articles=False, fetch_images=True, min_words=1)
        body_size = 1
        result = rmf.run_fetch(**options)
        self.assertEqual((result["image_fetches"], result["items_written"]), (60, 3))
        (self.state_dir / "feed_items.json").unlink()
        body_size = 1024
        with patch.object(rmf, "MAX_IMAGE_RUN_BYTES", 2049):
            result = rmf.run_fetch(**options)
        self.assertEqual((result["image_fetches"], result["image_bytes"], result["items_written"]), (2, 2048, 3))

    def test_exact_leading_title_echo_is_removed_on_fetch_and_cached_reuse(self) -> None:
        self._write_cfg('sources.toml', '[pinned]\nnotes="https://example.com/rss"\n')
        title = 'A title & More'
        body = 'Actual article content. ' * 100
        for leading in ('**[A title & More](https://example.com/story)**',
                        '# A title & More', '### [A title & More](https://example.com/story)',
                        '[A title & More](https://example.com/story)', '**A title & More**'):
            with self.subTest(leading=leading):
                self.assertEqual(rmf.strip_leading_title_echo(leading + '\n\n' + body, title), body)
        for unchanged in ('**A different title**\n\n' + body,
                          'A title & More\ncontinues the same paragraph.',
                          'A title & More is a sentence.\n\n' + body,
                          '## [ESSAYS] A title & More\n\n' + body):
            self.assertEqual(rmf.strip_leading_title_echo(unchanged, title), unchanged)
        feed = ('<rss><channel><item><title>A title &amp; More</title>'
                '<link>https://example.com/story</link><description><![CDATA['
                '<p><strong><a href="/story">A title &amp; More</a></strong></p>'
                '<p>' + body + '</p>]]></description></item></channel></rss>').encode()
        cached = dict(id=rmf.make_item_id('notes', 'https://example.com/story'), kind='news',
                      title=title, source='Notes', url='https://example.com/story',
                      body_md='**[A title & More](https://example.com/story)**\n\n' + body.strip(),
                      teaser='Cached title echo', read_min=1, tags=[],
                      published_at=self.now.strftime('%Y-%m-%dT%H:%M:%SZ'))
        for reuse_cached in (False, True):
            if reuse_cached:
                rmf.write_feed_items_atomic(self.state_dir, [cached], now=self.now)
            rmf.run_fetch(config_dir=self.cfg_dir, state_dir=self.state_dir, now=self.now,
                          fetch_articles=False, fetcher=lambda url, **kw: (url, feed, 'application/rss+xml'))
            item = balance_deck.read_feed_items(self.state_dir / 'feed_items.json')[0]
            self.assertEqual(item['body_md'], body.strip())
            self.assertTrue(item['teaser'].startswith('Actual article content.'))

    def test_discovery_provenance_uses_publisher_domain_and_feed_label(self) -> None:
        self._write_cfg('sources.toml', '[discovery]\nnews = {url="https://feeds.example.com/rss", label="Hacker News Best"}\n')
        feed = b'<rss><channel><item><title>Good tools</title><link>https://www.example.com/story</link><description>Body.</description></item></channel></rss>'
        rmf.run_fetch(config_dir=self.cfg_dir, state_dir=self.state_dir, now=self.now,
                      fetch_articles=False, min_words=1, fetcher=lambda url, **kw: (url, feed, 'application/rss+xml'))
        item = balance_deck.read_feed_items(self.state_dir / 'feed_items.json')[0]
        self.assertEqual((item['source'], item['tier'], item['via']),
                         ('example.com', 'discovery', 'Hacker News'))

    def test_score_ranked_round_robin_and_cap_even_when_buckets_shrink(self) -> None:
        candidates = []
        for source, count in [('first', 6), ('second', 2), ('third', 3)]:
            for index in range(count):
                candidates.append(dict(id=f'{source}-{index}', kind='news', title=f'{source} story',
                                       url=f'https://example.com/{source}/{index}', source=source,
                                       published_at=(self.now - dt.timedelta(hours=index)).isoformat(),
                                       _bucket='pinned' if source == 'first' else 'discovery'))
        items = rmf.score_and_select_items(candidates, taste={}, downvoted_ids=set(), seen_ids=set(),
                                          existing_items=[], now=self.now)
        sources = [item['source'] for item in items]
        self.assertEqual(sources[:6], ['first', 'second', 'third', 'first', 'second', 'third'])
        self.assertEqual(sources.count('first'), 4)
        for i in range(1, len(sources)):
            if sources[i] == sources[i - 1]:
                self.assertEqual(set(sources[i:]), {sources[i]})
        for source in set(sources):
            self.assertEqual([it['id'] for it in items if it['source'] == source],
                             [f'{source}-{i}' for i in range(sources.count(source))])

    def test_every_head_and_tail_and_stratechery_delivery_settings(self) -> None:
        title = "Let Your Agent Learn on the Job"
        md = f"""# {title}

by [Grant Harvey](https://every.to/@grantharvey)in [Context Window](https://every.to/context-window)

Midjourney/Every illustration.

***Our holiday sale is still on:*** *Get [a year of Every for $216](https://every.to/holiday/offer).*

*Was this newsletter forwarded to you? [Sign up](https://every.to/account) to get it in your inbox.*

Thesis: 2027

#### Do the job once, then make it a skill

**Don’t start by building a skill. Start by doing your job.**

***[Grant Harvey](https://every.to/@grantharvey)**** discusses the experiment.

Read [the full story](https://every.to/story)by [the author](https://every.to/@grantharvey).

---

***[Grant Harvey](https://every.to/@grantharvey)*** *is a staff writer at Every. To read more essays like this, subscribe to [Every](https://every.to/subscribe) and follow us on X at [@every](http://twitter.com/every) and on [LinkedIn](https://www.linkedin.com/company/everyinc/).*

*Everyone’s a builder now. [Every All Access](https://every.to/build-2027) gets you the full membership plus the Builder Pack, with $8,000+ in credits for the tools we build with.*

[Subscribe](https://every.to/subscribe?utm_cta_source=post_button)
"""
        self.assertEqual(rmf.clean_article_md(md, title, "Every"), """#### Do the job once, then make it a skill

**Don’t start by building a skill. Start by doing your job.**

***[Grant Harvey](https://every.to/@grantharvey)*** discusses the experiment.

Read [the full story](https://every.to/story) by [the author](https://every.to/@grantharvey).""")
        stratechery = ("By Ben Thompson\n\n(Photo by a photographer / Getty Images)\n\n"
                       "Analysis begins here.\n\nOpen delivery settings and uncheck the box.\n\n"
                       "```text\nsubscribe * code\n# code\n```\n\nA final thought.\n"
                       "The [comments section is here](https://example.org/comments)")
        self.assertEqual(rmf.clean_article_md(stratechery, "Other title", "Stratechery"),
                         "Analysis begins here.\n\n```text\nsubscribe * code\n# code\n```\n\nA final thought.")
        self.assertEqual(rmf.clean_article_md("[Comments](https://lobste.rs/s/example)", "", "Lobsters"), "")
        settings = f"Manage [delivery settings](https://example.org/{'a' * 400}) for this post."
        self.assertEqual(rmf.clean_article_md(settings, "", "Stratechery"), "")

    def test_floor_roundup_and_title_tags_apply_after_refetch_and_in_preflight(self) -> None:
        self._write_cfg("sources.toml", '[pinned]\nlobsters="https://lobste.rs/rss"\n')
        words = "word " * 299 + "word"
        short = "word " * 298 + "word"
        entries = {
            "exact": f"<p>{words}</p>",
            "near": f"<p>{short}</p><p>Subscribe to add words.</p>",
            "comments": '<a href="https://lobste.rs/s/example">Comments</a>',
            "roundup": f'<p><a href="https://example.org/path">{words}</a></p>',
            "teaser": "<p>Short teaser.</p>",
        }
        feed = ("<rss><channel><title>Lobsters Best</title>" + "".join(
            f'<item><title>[ESSAYS] {key}</title><link>https://example.org/{key}</link>'
            f'<description><![CDATA[{body}]]></description></item>' for key, body in entries.items()
        ) + "</channel></rss>").encode()
        calls = []

        def fetch(url, **kwargs):
            if url == "https://lobste.rs/rss":
                return url, feed, "text/xml"
            calls.append(url.rsplit("/", 1)[-1])
            if url.endswith("/teaser"):
                return url, f"<article><p>{words}</p></article>".encode(), "text/html"
            raise rmf.FetchError("full article unavailable")

        rmf.run_fetch(config_dir=self.cfg_dir, state_dir=self.state_dir, now=self.now, fetcher=fetch)
        items = balance_deck.read_feed_items(self.state_dir / "feed_items.json")
        self.assertEqual({item["title"] for item in items}, {"exact", "teaser"})
        self.assertEqual(set(calls), {"near", "comments", "roundup", "teaser"})
        self.assertTrue(all(item["source"] == "Lobsters" and item["tags"] == ["ESSAYS"] for item in items))
        stale_items = items + [{**items[0], "id": key, "body_md": rmf.html_to_markdown(entries[key])}
                               for key in ("near", "comments", "roundup")]
        rmf.write_feed_items_atomic(self.state_dir, stale_items, now=self.now)
        rc, summary = rmf.preflight_status(self.state_dir, min_unseen=3, now=self.now)
        self.assertEqual((rc, summary["unseen_count"]), (0, 2))
        self.assertEqual(rmf.build_parser().parse_args(["--min-words", "200"]).min_words, 200)

    def test_publication_name_uses_rss_atom_label_then_key_fallback(self) -> None:
        self.assertEqual(rmf.parse_feed_xml(RSS_SAMPLE, source_key="every_to")[0]["source"], "Systems Notes")
        self.assertEqual(rmf.parse_feed_xml(ATOM_SAMPLE, source_key="jvns")[0]["source"], "Craft Essays")
        self.assertEqual(rmf.parse_feed_xml(ATOM_SAMPLE, source_key="jvns", source_label="Julia Evans")[0]["source"],
                         "Julia Evans")
        self.assertEqual(rmf.publication_name("jvns"), "Julia Evans")
        self.assertEqual(rmf.publication_name("every_to"), "Every")
        self.assertEqual(rmf.publication_name("every_to", feed_title="Every (reader@example.org)"), "Every")
        self.assertEqual(rmf.publication_name("stratechery_free", feed_title="Stratechery — Free"), "Stratechery")
        self.assertEqual(rmf.publication_name("stratechery_free", feed_title="Stratechery by Ben Thompson"), "Stratechery")
        self.assertEqual(rmf.publication_name("another_feed_name"), "Another Feed Name")

    def test_quality_feedback_does_not_demote_the_publisher(self) -> None:
        broken = dict(id="broken-story", title="Broken story", url="https://example.org/broken")
        newer = dict(id="new-story", title="New story", url="https://example.org/new",
                     published_at=self.now.isoformat())
        older = dict(id="old-story", title="Old story", url="https://example.com/old",
                     published_at=(self.now - dt.timedelta(hours=1)).isoformat())
        for flags, expected in ((set(), "old-story"), ({"broken-story"}, "new-story")):
            selected = rmf.score_and_select_items(
                [newer, older], taste={}, downvoted_ids={"broken-story"}, quality_ids=flags,
                seen_ids={"broken-story"}, existing_items=[broken], max_active=1, now=self.now,
            )
            self.assertEqual([item["id"] for item in selected], [expected])

    def test_config_security_refuses_symlinks_world_writable_and_oversized(self) -> None:
        real_cfg = self.root / "real_sources.toml"
        real_cfg.write_text('[pinned]\na = "https://example.org/rss"\n', encoding="utf-8")
        os.chmod(real_cfg, 0o600)

        # Symlinked sources.toml rejected
        sym = self.cfg_dir / "sources.toml"
        sym.symlink_to(real_cfg)
        with self.assertRaises(rmf.ConfigError):
            rmf.load_sources_config(self.cfg_dir)
        sym.unlink()

        # World-writable sources.toml rejected
        self._write_cfg("sources.toml", '[pinned]\na = "https://example.org/rss"\n', mode=0o666)
        with self.assertRaises(rmf.ConfigError):
            rmf.load_sources_config(self.cfg_dir)

        # Oversized sources.toml rejected
        self._write_cfg("sources.toml", "#" * (rmf.CONFIG_MAX_BYTES + 16), mode=0o600)
        with self.assertRaises(rmf.ConfigError):
            rmf.load_sources_config(self.cfg_dir)

        # Symlinked taste.md rejected
        real_taste = self.root / "real_taste.md"
        real_taste.write_text("# Taste\n", encoding="utf-8")
        os.chmod(real_taste, 0o600)
        (self.cfg_dir / "taste.md").symlink_to(real_taste)
        with self.assertRaises(rmf.ConfigError):
            rmf.load_taste_profile(self.cfg_dir)

    def test_diversity_cap_downvote_filtering_and_preflight_exit_codes(self) -> None:
        # Seed desk.db with one downvoted item and one seen item
        db_path = self.state_dir / "desk.db"
        d = desk_d.DeskDaemon(db_path=db_path, now_fn=lambda: self.now)
        try:
            d.record_feed_vote(item_id="feed-a-0000000000", kind="news", vote="down")
            d.record_feed_vote(item_id="feed-a-0000000001", kind="news", vote="seen")
        finally:
            d.close()

        down_ids, _up_ids, seen_ids = rmf.load_feed_votes(db_path)
        self.assertIn("feed-a-0000000000", down_ids)
        self.assertIn("feed-a-0000000001", seen_ids)

        # 8 candidates from feed-a + 8 candidates from feed-b -> max 4 per source in unseen top 30
        cands = []
        for src in ("feed-a", "feed-b"):
            for idx in range(8):
                iid = f"{src}-{idx:010d}"
                cands.append({
                    "id": iid,
                    "kind": "news",
                    "title": f"{src} story {idx}",
                    "source": src,
                    "url": f"https://{src}.example.org/p/{idx}",
                    "teaser": f"Teaser for {idx}.",
                    "body_md": "Clean body text.",
                    "published_at": (self.now - dt.timedelta(hours=idx)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "read_min": 4,
                    "tags": [],
                    "_bucket": "pinned",
                    "_source_key": src,
                })
        existing_seen = [{
            "id": "feed-a-0000000001",
            "kind": "news",
            "title": "Already seen recent story",
            "source": "feed-a",
            "url": "https://feed-a.example.org/p/1",
            "teaser": "Seen teaser.",
            "body_md": "Seen body.",
            "published_at": (self.now - dt.timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "read_min": 3,
            "tags": [],
        }]

        picked = rmf.score_and_select_items(
            cands,
            taste={"interests": [], "skips": []},
            downvoted_ids=down_ids,
            seen_ids=seen_ids,
            existing_items=existing_seen,
            now=self.now,
            max_per_source=4,
            max_active=30,
        )
        ids = {it["id"] for it in picked}
        self.assertNotIn("feed-a-0000000000", ids)
        self.assertIn("feed-a-0000000001", ids)
        unseen_a = [it for it in picked if it["source"] == "feed-a" and it["id"] not in seen_ids]
        unseen_b = [it for it in picked if it["source"] == "feed-b" and it["id"] not in seen_ids]
        self.assertEqual(len(unseen_a), 4)
        self.assertEqual(len(unseen_b), 4)

        # Preflight: missing stash -> exit 0 (needs refresh)
        rc0, s0 = rmf.preflight_status(self.state_dir, min_unseen=10, max_age_hours=12.0, now=self.now)
        self.assertEqual(rc0, 0)
        self.assertTrue(s0["needs_refresh"])

        # Write 12 unseen fresh items -> exit 10 (quiet, 0 work needed)
        fresh_items = [
            {
                "id": f"fresh-{i:02d}", "kind": "news", "title": f"Fresh {i}", "source": "Blog",
                "url": f"https://example.org/f/{i}", "teaser": "T.", "body_md": "Body text. " * 150,
                "published_at": self.now.strftime("%Y-%m-%dT%H:%M:%SZ"), "read_min": 3, "tags": [],
            }
            for i in range(12)
        ]
        rmf.write_feed_items_atomic(self.state_dir, fresh_items, now=self.now)
        rc10, s10 = rmf.preflight_status(self.state_dir, min_unseen=10, max_age_hours=12.0, now=self.now + dt.timedelta(hours=2))
        self.assertEqual(rc10, 10)
        self.assertFalse(s10["needs_refresh"])

        # Same 12 items but 14 hours old -> exit 0 (stale, needs refresh)
        rc_stale, s_stale = rmf.preflight_status(self.state_dir, min_unseen=10, max_age_hours=12.0, now=self.now + dt.timedelta(hours=14))
        self.assertEqual(rc_stale, 0)
        self.assertTrue(s_stale["needs_refresh"])

    def test_single_wall_clock_deadline_aborts_hung_dns_and_slow_responses(self) -> None:
        pub_ip = _ipv4(93, 184, 216, 34)
        pub_resolver = _fake_resolver({"slow.example.org": [(socket.AF_INET, pub_ip)]})

        # 1) Hung DNS resolution must abort within the single wall-clock deadline
        release_dns = threading.Event()

        def _hung_resolver(_host: str, _port: int, type: int = 0):
            release_dns.wait(timeout=3.0)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (pub_ip, 443))]

        t0 = time.monotonic()
        try:
            with self.assertRaises(rmf.FetchError) as ctx:
                rmf.fetch_url("https://slow.example.org/feed.xml", timeout=0.12, resolver=_hung_resolver)
        finally:
            release_dns.set()
        elapsed_dns = time.monotonic() - t0
        self.assertIn("timed out", str(ctx.exception).lower())
        self.assertLess(elapsed_dns, 0.7)

        # 2) Trickle body via mock socket must update socket timeout with shrinking values and abort on deadline
        timeouts_seen: List[float] = []

        class _RecordingSock:
            def settimeout(self, val: float) -> None:
                timeouts_seen.append(float(val))

            def close(self) -> None:
                pass

        class _TrickleResponse(_FakeResponse):
            def __init__(self) -> None:
                super().__init__(200, b"", {"Content-Type": "text/plain"})
                self._left = 20

            def read1(self, amt: int = 16384) -> bytes:
                if self._left <= 0:
                    return b""
                self._left -= 1
                time.sleep(0.05)
                return b"0123456789"

        class _TrickleConn(_FakeConnection):
            def __init__(self) -> None:
                super().__init__(lambda _m, _p, _h: _TrickleResponse())
                self.sock = _RecordingSock()

        t1 = time.monotonic()
        with self.assertRaises(rmf.FetchError) as ctx2:
            rmf.fetch_url(
                "https://slow.example.org/trickle",
                timeout=0.16,
                resolver=pub_resolver,
                connection_factory=lambda **kw: _TrickleConn(),
            )
        elapsed_mock = time.monotonic() - t1
        self.assertIn("deadline", str(ctx2.exception).lower())
        self.assertLess(elapsed_mock, 0.7)
        self.assertGreaterEqual(len(timeouts_seen), 3)
        self.assertTrue(all(v > 0 for v in timeouts_seen))
        self.assertGreater(timeouts_seen[0], timeouts_seen[-1])

        # 3) Real loopback TCP slow-loris server (slow headers + slow body under Connection: close)
        loopback = _ipv4(127, 0, 0, 1)
        for mode in ("slow-headers", "slow-body"):
            stop_srv = threading.Event()
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind((loopback, 0))
            port = srv.getsockname()[1]
            srv.listen(1)

            def _serve(s: socket.socket, m: str, stop_ev: threading.Event) -> None:
                try:
                    s.settimeout(2.0)
                    client, _addr = s.accept()
                    with client:
                        client.settimeout(0.5)
                        try:
                            client.recv(4096)
                        except OSError:
                            pass
                        if m == "slow-headers":
                            client.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\n")
                            for idx in range(25):
                                if stop_ev.wait(0.05):
                                    break
                                client.sendall(f"X-Slow-{idx}: 1\r\n".encode("ascii"))
                            client.sendall(b"\r\n")
                        else:
                            client.sendall(
                                b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nConnection: close\r\n\r\n"
                            )
                            for _ in range(30):
                                if stop_ev.wait(0.05):
                                    break
                                client.sendall(b"a")
                except OSError:
                    pass
                finally:
                    try:
                        s.close()
                    except OSError:
                        pass

            th = threading.Thread(target=_serve, args=(srv, mode, stop_srv), daemon=True)
            th.start()
            t_start = time.monotonic()
            try:
                with self.assertRaises(rmf.FetchError, msg=f"expected deadline error for {mode}") as ctx3:
                    rmf.fetch_url(
                        f"http://slow.example.org/{mode}",
                        timeout=0.18,
                        resolver=pub_resolver,
                        connection_factory=lambda **kw: http.client.HTTPConnection(loopback, port, timeout=kw["timeout"]),
                    )
            finally:
                stop_srv.set()
                th.join(timeout=1.0)
            elapsed_real = time.monotonic() - t_start
            self.assertIn("deadline", str(ctx3.exception).lower())
            self.assertLess(elapsed_real, 0.8)

    def test_jev_subprocess_scoring_is_absent(self) -> None:
        self.assertFalse(hasattr(rmf, "_score_with_jev"))
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                rmf.build_parser().parse_args(["--jev"])


if __name__ == "__main__":
    unittest.main()
