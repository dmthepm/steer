#!/usr/bin/env python3
"""Slice 3: the REAL Herdr media fetcher (media.js PY_MEDIA) and attachment reader
(attachments.js PY_READ_ATTACHMENT), run end-to-end exactly as the mod runs them
(`python3 -c <script> ...`) against real local HTTP servers, plus the RECIPE.md contract."""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
HERDR = ROOT / "herdr" / "steer"
MOD = HERDR / "mods" / "steer"

PNG = bytes.fromhex("89504e470d0a1a0a") + b"\x00\x00\x00\rIHDR" + b"\x00" * 40
JPEG = bytes.fromhex("ffd8ffe0") + b"\x00\x10JFIF" + b"\x00" * 40
WEBP = b"RIFF" + (40).to_bytes(4, "little") + b"WEBPVP8 " + b"\x00" * 32
GIF = b"GIF89a" + b"\x01\x00\x01\x00" + b"\x00" * 30
# Already in the helper's canonical re-serialized form, so the cached bytes equal the body.
SAFE_SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"><defs><linearGradient id="g" /></defs><rect fill="url(#g)" width="4" height="4" /></svg>'
TOKEN = "test-bearer-token-123456"
MAX = 8 * 1024 * 1024


def extract_script(js_file: Path, const: str) -> str:
    src = js_file.read_text(encoding="utf-8")
    m = re.search(r"export const " + const + r" = String\.raw`(.*?)`;", src, re.S)
    assert m, f"{const} not found in {js_file.name}"
    body = m.group(1)
    assert "${" not in body, f"{const} must not interpolate"
    return body


PY_MEDIA = extract_script(MOD / "media.js", "PY_MEDIA")
PY_READ_ATTACHMENT = extract_script(MOD / "attachments.js", "PY_READ_ATTACHMENT")


def sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


class Route:
    def __init__(self, status: int = 200, body: bytes = b"", ctype: str = "image/png",
                 headers: Optional[Dict[str, str]] = None, chunked: bool = False, no_length: bool = False,
                 gate: Optional[threading.Event] = None, started: Optional[threading.Event] = None):
        self.status, self.body, self.ctype = status, body, ctype
        self.gate, self.started = gate, started
        self.headers = headers or {}
        self.chunked, self.no_length = chunked, no_length


class Server:
    """Tiny real HTTP server; records every request (path + Authorization header)."""

    def __init__(self, routes: Optional[Callable[[str], Route]] = None, require_token: Optional[str] = TOKEN):
        self.hits: List[Tuple[str, str]] = []
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):  # noqa: D401
                pass

            def do_GET(self):  # noqa: N802
                auth = self.headers.get("Authorization", "")
                outer.hits.append((self.path, auth))
                if require_token is not None and auth != f"Bearer {require_token}":
                    self._send(Route(401, b'{"error":"unauthorized"}', "application/json"))
                    return
                self._send(routes(self.path) if routes else Route(404, b"nf", "text/plain"))

            def _send(self, r: Route):
                if r.started is not None:
                    r.started.set()
                if r.gate is not None:
                    r.gate.wait(20)
                self.send_response(r.status)
                self.send_header("Content-Type", r.ctype)
                for k, v in r.headers.items():
                    self.send_header(k, v)
                if r.chunked:
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    step = 256 * 1024
                    for i in range(0, len(r.body), step):
                        part = r.body[i:i + step]
                        try:
                            self.wfile.write(f"{len(part):x}\r\n".encode() + part + b"\r\n")
                        except OSError:
                            return
                    try:
                        self.wfile.write(b"0\r\n\r\n")
                    except OSError:
                        pass
                    return
                if not r.no_length:
                    self.send_header("Content-Length", str(len(r.body)))
                else:
                    self.send_header("Connection", "close")
                self.end_headers()
                try:
                    self.wfile.write(r.body)
                except OSError:
                    pass

            do_CONNECT = do_GET

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class MediaHelperTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "herdr-app"
        self.home.mkdir(mode=0o700)
        self.servers: List[Server] = []

    def tearDown(self):
        for s in self.servers:
            s.close()
        self.tmp.cleanup()

    def server(self, routes=None, require_token=TOKEN) -> Server:
        s = Server(routes, require_token)
        self.servers.append(s)
        return s

    def origin(self, srv: Server) -> Dict[str, str]:
        canon = f"http://127.0.0.1:{srv.port}"
        return {"base": srv.base, "canon": canon, "hash": sha(canon)[:24],
                "acct": f"http_127.0.0.1_{srv.port}_{sha(canon)[:16]}"}

    def install_token(self, acct: str, token: str = TOKEN) -> Path:
        d = self.home / "data" / "steer" / "tokens"
        d.mkdir(parents=True, mode=0o700, exist_ok=True)
        for p in (self.home / "data", self.home / "data" / "steer", d):
            os.chmod(p, 0o700)
        f = d / f"{acct}.token"
        f.write_text(token + "\n")
        os.chmod(f, 0o600)
        return f

    def run_helper(self, args: List[str], env: Optional[Dict[str, str]] = None) -> Tuple[int, dict, List[str]]:
        argv = [sys.executable, "-c", PY_MEDIA, *args]
        full_env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
        full_env.update(env or {})
        r = subprocess.run(argv, capture_output=True, text=True, timeout=60, env=full_env, check=False)
        try:
            out = json.loads(r.stdout or "null") or {}
        except json.JSONDecodeError:
            self.fail(f"helper printed non-JSON: {r.stdout!r} {r.stderr!r}")
        return r.returncode, out, argv

    def fetch(self, srv: Server, item="7", idx="0", *, demo="0", token_file="", env=None, o=None):
        o = o or self.origin(srv)
        code, out, argv = self.run_helper(
            ["fetch", str(self.home), o["base"], o["canon"], o["hash"], item, idx, o["acct"], "none", demo, token_file],
            env=env,
        )
        self.assertNotIn(TOKEN, " ".join(argv), "bearer token leaked into argv")
        return code, out

    def media_dir(self, srv: Server) -> Path:
        return self.home / "data" / "steer" / "media" / self.origin(srv)["hash"]

    def make_media_dir(self, srv: Server) -> Path:
        """Pre-create the cache exactly as the helper would (every level 0700)."""
        d = self.media_dir(srv)
        cur = self.home
        for seg in d.relative_to(self.home).parts:
            cur = cur / seg
            cur.mkdir(mode=0o700, exist_ok=True)
            os.chmod(cur, 0o700)
        return d

    # ---- happy paths ---------------------------------------------------------------------

    def test_valid_images_cached_0600_in_0700_origin_dir(self):
        bodies = {"/media/7/0": (PNG, "image/png", "png"), "/media/7/1": (JPEG, "image/jpeg", "jpg"),
                  "/media/7/2": (WEBP, "image/webp", "webp"), "/media/7/3": (GIF, "image/gif", "gif"),
                  "/media/7/4": (SAFE_SVG, "image/svg+xml", "svg")}
        srv = self.server(lambda p: Route(200, bodies[p][0], bodies[p][1]) if p in bodies else Route(404))
        o = self.origin(srv)
        self.install_token(o["acct"])
        for i in range(5):
            code, out = self.fetch(srv, idx=str(i))
            self.assertEqual(code, 0, out)
            ext = bodies[f"/media/7/{i}"][2]
            self.assertEqual(out["path"], f"data/steer/media/{o['hash']}/7-{i}.{ext}")
            f = self.home / out["path"]
            self.assertEqual(f.read_bytes(), bodies[f"/media/7/{i}"][0])
            self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.media_dir(srv).stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((self.home / "data" / "steer" / "media").stat().st_mode), 0o700)
        # Bearer sent, and only to the origin.
        self.assertTrue(all(a == f"Bearer {TOKEN}" for _p, a in srv.hits))

    def test_demo_loopback_sends_no_token(self):
        srv = self.server(lambda p: Route(200, PNG), require_token=None)
        code, out = self.fetch(srv, demo="1")
        self.assertEqual(code, 0, out)
        self.assertEqual(srv.hits, [("/media/7/0", "")])

    def test_no_token_refuses_without_request(self):
        srv = self.server(lambda p: Route(200, PNG))
        code, out = self.fetch(srv)
        self.assertEqual((code, out["error"]), (42, "no_token"))
        self.assertEqual(srv.hits, [])

    def test_explicit_token_file_requires_0600(self):
        srv = self.server(lambda p: Route(200, PNG))
        d = Path(self.tmp.name) / "tok"
        d.mkdir(mode=0o700)
        f = d / "steer.token"
        f.write_text(TOKEN)
        os.chmod(f, 0o644)
        code, out = self.fetch(srv, token_file=str(f))
        self.assertEqual(code, 42, "group/world-readable token file must be refused")
        os.chmod(f, 0o600)
        code, out = self.fetch(srv, token_file=str(f))
        self.assertEqual(code, 0, out)

    # ---- size caps ------------------------------------------------------------------------

    def test_rejects_oversize_content_length(self):
        srv = self.server(lambda p: Route(200, PNG + b"\x00" * (MAX + 1 - len(PNG))))
        self.install_token(self.origin(srv)["acct"])
        code, out = self.fetch(srv)
        self.assertEqual((code, out["error"]), (45, "too_large"))
        self.assertFalse(self.media_dir(srv).exists() and any(self.media_dir(srv).iterdir()))

    def test_rejects_oversize_chunked_stream(self):
        srv = self.server(lambda p: Route(200, PNG + b"\x00" * (MAX + 4096), chunked=True))
        self.install_token(self.origin(srv)["acct"])
        code, out = self.fetch(srv)
        self.assertEqual((code, out["error"]), (45, "too_large"))
        self.assertFalse(self.media_dir(srv).exists() and any(self.media_dir(srv).iterdir()))

    def test_accepts_exactly_8_mib(self):
        srv = self.server(lambda p: Route(200, PNG + b"\x00" * (MAX - len(PNG)), no_length=True))
        self.install_token(self.origin(srv)["acct"])
        code, out = self.fetch(srv)
        self.assertEqual(code, 0, out)
        self.assertEqual(out["bytes"], MAX)

    # ---- type checks ----------------------------------------------------------------------

    def test_rejects_spoofed_mime_and_bad_magic(self):
        cases = {
            "/media/7/0": Route(200, b"<html><script>alert(1)</script></html>", "image/png"),
            "/media/7/1": Route(200, PNG, "image/jpeg"),
            "/media/7/2": Route(200, b"\x00\x01garbage", "image/gif"),
            "/media/7/3": Route(200, PNG, "text/html"),
            "/media/7/4": Route(200, SAFE_SVG, "application/octet-stream"),
        }
        srv = self.server(lambda p: cases[p])
        self.install_token(self.origin(srv)["acct"])
        for i in range(5):
            code, out = self.fetch(srv, idx=str(i))
            self.assertEqual(code, 46, (i, out))
        self.assertFalse(self.media_dir(srv).exists() and any(self.media_dir(srv).iterdir()))

    def test_rejects_unsafe_svg(self):
        bad = [
            b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><rect/></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><foreignObject><p>x</p></foreignObject></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><image href="https://evil.example/x.png"/></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><use xlink:href="file:///etc/passwd#a"/></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><a href="javascript:alert(1)"><rect/></a></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><rect style="fill:url(http://evil.example/p)"/></svg>',
            b'<!DOCTYPE svg [<!ENTITY x SYSTEM "file:///etc/passwd">]><svg xmlns="http://www.w3.org/2000/svg">&x;</svg>',
            # Parsed allowlist (t8): decoded values, element / namespace allowlist, no declarations.
            b'<svg xmlns="http://www.w3.org/2000/svg"><a href="&#106;avascript:alert(1)"><rect/></a></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><rect fill="&#x6A;avascript:x" width="1" height="1"/></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><defs><g id="a"/></defs><use href="#a"/></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><a href="#x"><rect/></a></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><rect><animate attributeName="x" to="9"/></rect></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><rect><set attributeName="x" to="9"/></rect></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><style>rect{fill:red}</style></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><filter><feImage href="#a"/></filter></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><image href="#a"/></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><scr<!-- x -->ipt>alert(1)</script></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><!-- ok --><script>alert(1)</script></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><![CDATA[<script>alert(1)</script>]]></svg>',
            b'<?xml-stylesheet href="https://evil.example/x.css"?><svg xmlns="http://www.w3.org/2000/svg"/>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><?php x ?><rect/></svg>',
            b'<!ATTLIST svg onload CDATA "alert(1)"><svg xmlns="http://www.w3.org/2000/svg"/>',
            b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:h="http://www.w3.org/1999/xhtml"><h:p>x</h:p></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:e="urn:evil"><rect e:x="1"/></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><rect style="fill:url(#g)"/></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><rect style="fill:u\\72l(x)"/></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><rect fill="url(https://evil.example/p)"/></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><rect fill="d&#x61;ta:x"/></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><rect ONCLICK="x"/></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><linearGradient href="other.svg#g"/></svg>',
            b'<html><svg xmlns="http://www.w3.org/2000/svg"/></html>',
        ]
        srv = self.server(lambda p: Route(200, bad[int(p.rsplit("/", 1)[1])], "image/svg+xml"))
        self.install_token(self.origin(srv)["acct"])
        for i in range(len(bad)):
            code, out = self.fetch(srv, idx=str(i))
            self.assertEqual(code, 46, (i, out))
            self.assertIn(out["error"], ("unsafe_svg", "bad_type"))
        self.assertFalse(self.media_dir(srv).exists() and any(self.media_dir(srv).iterdir()))

    def test_static_svg_is_reserialized_from_the_parsed_tree(self):
        body = (b'<?xml version="1.0" encoding="UTF-8"?>\n<!-- made by a tool -->\n'
                b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 4 4">'
                b'<defs><linearGradient id="g"><stop offset="0" stop-color="#fff"/></linearGradient></defs>'
                b'<!-- inner --><rect fill="url(#g)" width="4" height="4"/><text x="1" y="2">https://plain.text</text></svg>')
        srv = self.server(lambda p: Route(200, body, "image/svg+xml"), require_token=None)
        code, out = self.fetch(srv, demo="1")
        self.assertEqual(code, 0, out)
        stored = (self.home / out["path"]).read_bytes()
        self.assertTrue(stored.startswith(b'<svg xmlns="http://www.w3.org/2000/svg"'), stored[:60])
        self.assertNotIn(b"<!--", stored)
        self.assertNotIn(b"<?", stored)
        self.assertIn(b'fill="url(#g)"', stored)
        # Unprefixed (no namespace) SVG is normalized into the SVG namespace.
        srv2 = self.server(lambda p: Route(200, b'<svg width="2" height="2"><rect width="2" height="2"/></svg>', "image/svg+xml"),
                           require_token=None)
        code, out = self.fetch(srv2, demo="1")
        self.assertEqual(code, 0, out)
        self.assertEqual((self.home / out["path"]).read_bytes(),
                         b'<svg xmlns="http://www.w3.org/2000/svg" width="2" height="2"><rect width="2" height="2" /></svg>')

    # ---- filesystem hardening ---------------------------------------------------------------

    def test_refuses_symlinked_cache_dir(self):
        srv = self.server(lambda p: Route(200, PNG))
        o = self.origin(srv)
        self.install_token(o["acct"])
        media = self.home / "data" / "steer" / "media"
        media.mkdir(mode=0o700)
        os.chmod(media, 0o700)
        elsewhere = Path(self.tmp.name) / "elsewhere"
        elsewhere.mkdir(mode=0o700)
        (media / o["hash"]).symlink_to(elsewhere, target_is_directory=True)
        code, out = self.fetch(srv)
        self.assertEqual((code, out["error"]), (47, "unsafe_cache"))
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_refuses_symlinked_media_parent(self):
        srv = self.server(lambda p: Route(200, PNG))
        self.install_token(self.origin(srv)["acct"])
        elsewhere = Path(self.tmp.name) / "elsewhere"
        elsewhere.mkdir(mode=0o700)
        (self.home / "data" / "steer" / "media").symlink_to(elsewhere, target_is_directory=True)
        code, out = self.fetch(srv)
        self.assertEqual(code, 47, out)
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_refuses_group_writable_cache_dir(self):
        srv = self.server(lambda p: Route(200, PNG))
        self.install_token(self.origin(srv)["acct"])
        d = self.make_media_dir(srv)
        os.chmod(d, 0o770)
        code, out = self.fetch(srv)
        self.assertEqual(code, 47, out)

    def test_refuses_symlinked_target_file(self):
        srv = self.server(lambda p: Route(200, PNG))
        self.install_token(self.origin(srv)["acct"])
        d = self.make_media_dir(srv)
        victim = Path(self.tmp.name) / "victim.txt"
        victim.write_text("keep me")
        (d / "7-0.png").symlink_to(victim)
        code, out = self.fetch(srv)
        self.assertEqual((code, out["error"]), (47, "unsafe_cache"))
        self.assertEqual(victim.read_text(), "keep me")
        self.assertTrue((d / "7-0.png").is_symlink())

    # ---- network hardening ------------------------------------------------------------------

    def test_refuses_cross_origin_redirect_without_leaking_token(self):
        thief = self.server(lambda p: Route(200, PNG), require_token=None)
        srv = self.server(lambda p: Route(302, b"", "text/plain", {"Location": f"{thief.base}/steal.png"}))
        self.install_token(self.origin(srv)["acct"])
        code, out = self.fetch(srv)
        self.assertEqual((code, out["error"]), (43, "redirect"))
        self.assertEqual(thief.hits, [], "redirect target must never be contacted")

    def test_ignores_proxy_env(self):
        proxy = self.server(lambda p: Route(200, PNG), require_token=None)
        srv = self.server(lambda p: Route(200, PNG))
        self.install_token(self.origin(srv)["acct"])
        env = {"HTTP_PROXY": proxy.base, "http_proxy": proxy.base, "HTTPS_PROXY": proxy.base,
               "https_proxy": proxy.base, "ALL_PROXY": proxy.base, "NO_PROXY": "", "no_proxy": ""}
        code, out = self.fetch(srv, env=env)
        self.assertEqual(code, 0, out)
        self.assertEqual(proxy.hits, [], "ambient proxy must be ignored")
        self.assertEqual(len(srv.hits), 1)

    def test_rejects_invalid_ids_and_origin_mismatch(self):
        srv = self.server(lambda p: Route(200, PNG))
        o = self.origin(srv)
        self.install_token(o["acct"])
        for item, idx in [("../7", "0"), ("7", "0/../../x"), ("-1", "0"), ("7", "1e3"), ("12345678901", "0"),
                          ("7", ""), ("７", "0"), ("7 ", "0")]:
            code, out = self.fetch(srv, item=item, idx=idx)
            self.assertEqual((code, out.get("error")), (2, "invalid"), (item, idx))
        bad_origins = [
            dict(o, hash="0" * 24),
            dict(o, canon="http://127.0.0.1:1"),
            dict(o, acct="http_127.0.0.1_1_" + "0" * 16),
            dict(o, base="http://evil.example", canon="http://evil.example:80", hash=sha("http://evil.example:80")[:24]),
            dict(o, base=o["base"] + "?x=1"),
            dict(o, base=f"http://user:pw@127.0.0.1:{srv.port}"),
        ]
        for bo in bad_origins:
            code, out = self.fetch(srv, o=bo)
            self.assertEqual(code, 2, bo)
        self.assertEqual(srv.hits, [], "invalid input must be refused before any request")

    # ---- LRU + purge ------------------------------------------------------------------------

    def test_lru_prunes_oldest(self):
        srv = self.server(lambda p: Route(200, PNG))
        self.install_token(self.origin(srv)["acct"])
        d = self.make_media_dir(srv)
        now = time.time()
        for i in range(64):
            f = d / f"100-{i}.png"
            f.write_bytes(PNG)
            os.chmod(f, 0o600)
            os.utime(f, (now - 1000 + i, now - 1000 + i))
        code, out = self.fetch(srv)
        self.assertEqual(code, 0, out)
        self.assertEqual(out["pruned"], 1)
        names = sorted(p.name for p in d.iterdir())
        self.assertEqual(len(names), 64)
        self.assertNotIn("100-0.png", names, "oldest file must be pruned first")
        self.assertIn("7-0.png", names)
        self.assertIn("100-1.png", names)

    def test_lru_prunes_by_total_bytes(self):
        srv = self.server(lambda p: Route(200, PNG + b"\x00" * (4 * 1024 * 1024)))
        self.install_token(self.origin(srv)["acct"])
        d = self.make_media_dir(srv)
        now = time.time()
        for i in range(16):
            f = d / f"200-{i}.png"
            f.write_bytes(b"\x00" * (4 * 1024 * 1024))
            os.utime(f, (now - 500 + i, now - 500 + i))
        code, out = self.fetch(srv)
        self.assertEqual(code, 0, out)
        total = sum(p.stat().st_size for p in d.iterdir())
        self.assertLessEqual(total, 64 * 1024 * 1024)
        self.assertNotIn("200-0.png", {p.name for p in d.iterdir()})

    def test_401_purges_origin_cache_only(self):
        state = {"auth": True}
        srv = self.server(lambda p: Route(200, PNG) if state["auth"] else Route(401, b"{}", "application/json"),
                          require_token=None)
        other = self.server(lambda p: Route(200, JPEG, "image/jpeg"), require_token=None)
        self.assertEqual(self.fetch(srv, demo="1")[0], 0)
        self.assertEqual(self.fetch(other, demo="1")[0], 0)
        self.assertTrue(self.media_dir(srv).exists())
        state["auth"] = False
        code, out = self.fetch(srv, demo="1")
        self.assertEqual((code, out["error"]), (41, "auth"))
        self.assertFalse(self.media_dir(srv).exists(), "401 must purge this origin's cache")
        self.assertTrue(any(self.media_dir(other).iterdir()), "other origins stay cached")

    def test_purge_origin_and_purge_all(self):
        a = self.server(lambda p: Route(200, PNG), require_token=None)
        b = self.server(lambda p: Route(200, GIF, "image/gif"), require_token=None)
        self.fetch(a, demo="1")
        self.fetch(b, demo="1")
        code, out, _ = self.run_helper(["purge-origin", str(self.home), self.origin(a)["hash"]])
        self.assertEqual((code, out["removed"]), (0, 1))
        self.assertFalse(self.media_dir(a).exists())
        self.assertTrue(self.media_dir(b).exists())
        code, out, _ = self.run_helper(["purge-origin", str(self.home), "../../etc"])
        self.assertEqual(code, 2)
        code, out, _ = self.run_helper(["purge-all", str(self.home)])
        self.assertEqual(code, 0)
        left = sorted(p.name for p in (self.home / "data" / "steer" / "media").iterdir())
        self.assertEqual(left, [".epoch", ".lock"], "only the purge fence remains")

    # ---- purge fence (t8) -------------------------------------------------------------------

    def run_purge_race(self, purge_args):
        """Start a fetch, hold its response until a purge has run, then let it finish."""
        gate, started = threading.Event(), threading.Event()
        srv = self.server(lambda p: Route(200, PNG, gate=gate, started=started) if p == "/media/7/0" else Route(200, GIF, "image/gif"),
                          require_token=None)
        o = self.origin(srv)
        # Something already cached for this origin, so the purge has work to do.
        self.assertEqual(self.fetch(srv, idx="1", demo="1")[0], 0)
        argv = [sys.executable, "-c", PY_MEDIA, "fetch", str(self.home), o["base"], o["canon"], o["hash"], "7", "0",
                o["acct"], "none", "1", ""]
        env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        try:
            self.assertTrue(started.wait(20), "fetch never reached the server")
            code, out, _ = self.run_helper([a if a != "<hash>" else o["hash"] for a in purge_args])
            self.assertEqual(code, 0, out)
        finally:
            gate.set()
            stdout, _err = proc.communicate(timeout=60)
        return srv, o, proc.returncode, json.loads(stdout or "{}")

    def test_late_fetch_started_before_purge_origin_never_repopulates_disk(self):
        srv, o, code, out = self.run_purge_race(["purge-origin", str(self.home), "<hash>"])
        self.assertEqual((code, out.get("error")), (48, "purged"))
        d = self.media_dir(srv)
        self.assertEqual(sorted(p.name for p in d.iterdir()) if d.exists() else [], [], "no file and no temp file left")
        epoch = self.home / "data" / "steer" / "media" / ".epoch"
        self.assertEqual(epoch.read_text(), "1")
        self.assertEqual(stat.S_IMODE(epoch.stat().st_mode), 0o600)
        # A fetch that starts after the purge commits normally.
        code, out = self.fetch(srv, demo="1")
        self.assertEqual(code, 0, out)
        self.assertTrue((self.home / out["path"]).is_file())

    def test_late_fetch_started_before_purge_all_never_repopulates_disk(self):
        srv, _o, code, out = self.run_purge_race(["purge-all", str(self.home)])
        self.assertEqual((code, out.get("error")), (48, "purged"))
        d = self.media_dir(srv)
        self.assertFalse(d.exists() and any(d.iterdir()))

    def test_purge_during_credential_lookup_fences_fetch_before_any_temp_file(self):
        """The epoch is captured before the token lookup: a purge that runs inside the lookup
        (here: a fake secret-tool that purges, then answers) makes the fetch exit 48 without
        creating the origin folder, a temporary file, or the cached image."""
        tools = self.home.parent / "fake-bin"
        tools.mkdir(mode=0o700)
        helper = self.home.parent / "py_media.py"
        helper.write_text(PY_MEDIA)
        for purge in (["purge-origin", "<hash>"], ["purge-all"]):
            srv = self.server(lambda p: Route(200, PNG))
            o = self.origin(srv)
            args = [a if a != "<hash>" else o["hash"] for a in purge]
            fake = tools / "secret-tool"
            fake.write_text(
                f"#!{sys.executable} -I\n"
                "import subprocess, sys\n"
                f"subprocess.run([{sys.executable!r}, {str(helper)!r}, {args[0]!r}, {str(self.home)!r}"
                + "".join(f", {x!r}" for x in args[1:]) + "], check=True, capture_output=True)\n"
                f"sys.stdout.write({TOKEN!r})\n")
            fake.chmod(0o700)
            env = {"PATH": f"{tools}{os.pathsep}{os.environ.get('PATH', '')}"}
            before = (self.home / "data" / "steer" / "media" / ".epoch")
            start = int(before.read_text()) if before.exists() else 0
            code, out, argv = self.run_helper(
                ["fetch", str(self.home), o["base"], o["canon"], o["hash"], "7", "0", o["acct"], "linux", "0", ""], env=env)
            self.assertNotIn(TOKEN, " ".join(argv))
            self.assertEqual((code, out.get("error")), (48, "purged"), (purge, out))
            self.assertEqual(int(before.read_text()), start + 1, "the purge ran inside the lookup")
            self.assertEqual([p for p, _a in srv.hits], ["/media/7/0"], "request went out after the lookup")
            self.assertFalse(self.media_dir(srv).exists(), "no origin folder, so no temp file was ever created")
            root = self.home / "data" / "steer" / "media"
            self.assertEqual([p for p in root.rglob("*") if p.name.startswith(".tmp-") or p.suffix == ".png"], [])

    def test_refuses_symlinked_lock_or_epoch(self):
        srv = self.server(lambda p: Route(200, PNG), require_token=None)
        root = self.home / "data" / "steer" / "media"
        self.assertEqual(self.fetch(srv, demo="1")[0], 0)
        target = self.home / "elsewhere"
        target.write_text("5")
        for leaf in (".lock", ".epoch"):
            f = root / leaf
            backup = f.read_bytes() if f.exists() else None
            f.unlink(missing_ok=True)
            f.symlink_to(target)
            code, out = self.fetch(srv, demo="1")
            self.assertEqual(code, 47, (leaf, out))
            f.unlink()
            if backup is not None:
                f.write_bytes(backup)
                os.chmod(f, 0o600)
        self.assertEqual(target.read_text(), "5")


class AttachmentReaderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def read(self, path: Path | str, cap: int = 10 * 1024 * 1024) -> Tuple[int, dict]:
        r = subprocess.run([sys.executable, "-c", PY_READ_ATTACHMENT, str(path), str(cap)],
                           capture_output=True, text=True, timeout=60, check=False)
        return r.returncode, json.loads(r.stdout or "{}")

    def test_reads_allowed_files_in_server_wire_shape(self):
        for name, data, mime in [("shot one.png", PNG, "image/png"), ("p.jpg", JPEG, "image/jpeg"),
                                 ("p.webp", WEBP, "image/webp"), ("notes.md", b"# hi\n", "text/markdown"),
                                 ("log.txt", "café".encode(), "text/plain")]:
            p = self.dir / name
            p.write_bytes(data)
            code, out = self.read(p)
            self.assertEqual(code, 0, out)
            self.assertEqual(out["mime"], mime)
            self.assertEqual(base64.b64decode(out["data_b64"]), data)
            self.assertTrue(re.fullmatch(r"[A-Za-z0-9._-]+", out["name"]), out["name"])
        # deck_attachments.decode_dump_attachments accepts exactly this shape.
        sys.path.insert(0, str(ROOT))
        import deck_attachments
        p = self.dir / "shot.png"
        p.write_bytes(PNG)
        _c, out = self.read(p)
        decoded, _notes, _blobs = deck_attachments.decode_dump_attachments(
            [{"name": out["name"], "mime": out["mime"], "data_b64": out["data_b64"]}])
        self.assertEqual(decoded[0]["blob"], PNG)

    def test_refuses_symlink_directory_fifo_and_bad_types(self):
        real = self.dir / "real.png"
        real.write_bytes(PNG)
        link = self.dir / "link.png"
        link.symlink_to(real)
        self.assertEqual(self.read(link)[1]["error"], "symlink")
        d = self.dir / "folder.png"
        d.mkdir()
        self.assertEqual(self.read(d)[1]["error"], "not_file")
        fifo = self.dir / "pipe.txt"
        os.mkfifo(fifo)
        self.assertEqual(self.read(fifo)[1]["error"], "not_file")
        for name in ("x.gif", "x.svg", "x.html", "x.exe", "noext"):
            p = self.dir / name
            p.write_bytes(PNG)
            self.assertEqual(self.read(p)[1]["error"], "type", name)
        fake = self.dir / "fake.png"
        fake.write_bytes(b"<html>not a png</html>")
        self.assertEqual(self.read(fake)[1]["error"], "bad_type")
        bin_txt = self.dir / "bin.txt"
        bin_txt.write_bytes(b"\xff\xfe\x00bad")
        self.assertEqual(self.read(bin_txt)[1]["error"], "bad_text")
        self.assertEqual(self.read("relative/path.png")[1]["error"], "invalid")

    def test_names_keep_extension_when_long_or_punctuation_only(self):
        sys.path.insert(0, str(ROOT))
        import deck_attachments
        cases = [("a" * 200 + ".png", PNG, None), ("---.png", PNG, "---.png"), ("___.png", PNG, "upload.png"),
                 ("@@@.md", b"# x\n", "upload.md"), ("..hidden.txt", b"x", "hidden.txt"),
                 ("b" * 117 + ".markdown", b"# y\n", None)]
        for leaf, data, want in cases:
            p = self.dir / leaf
            p.write_bytes(data)
            code, out = self.read(p)
            self.assertEqual(code, 0, (leaf, out))
            ext = leaf.rsplit(".", 1)[1]
            self.assertTrue(out["name"].endswith("." + ext), out["name"])
            self.assertLessEqual(len(out["name"]), 120)
            self.assertTrue(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*|-[A-Za-z0-9._-]*", out["name"]), out["name"])
            if want:
                self.assertEqual(out["name"], want)
            decoded, _n, _b = deck_attachments.decode_dump_attachments(
                [{"name": out["name"], "mime": out["mime"], "data_b64": out["data_b64"]}])
            self.assertEqual(decoded[0]["blob"], data, leaf)
        self.assertEqual(len(self.read(self.dir / ("a" * 200 + ".png"))[1]["name"]), 120)

    def test_refuses_oversized_files(self):
        big = self.dir / "big.png"
        big.write_bytes(PNG + b"\x00" * (10 * 1024 * 1024))
        code, out = self.read(big)
        self.assertEqual((code, out["error"]), (3, "too_large"))
        ok = self.dir / "ok.png"
        ok.write_bytes(PNG + b"\x00" * (10 * 1024 * 1024 - len(PNG)))
        self.assertEqual(self.read(ok)[0], 0)
        # A smaller caller cap can only tighten, never loosen, the 5 MiB server limit.
        self.assertEqual(self.read(ok, cap=1024)[1]["error"], "too_large")
        self.assertEqual(self.read(ok, cap=50 * 1024 * 1024)[0], 0)

    def test_limits_match_server(self):
        import deck_attachments as da
        js = (MOD / "attachments.js").read_text(encoding="utf-8")
        self.assertIn("MAX_ATTACHMENTS = 4", js)
        self.assertEqual(da.MAX_UPLOAD_COUNT, 4)
        self.assertIn("MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024", js)
        self.assertEqual(da.MAX_UPLOAD_FILE_BYTES, 10 * 1024 * 1024)
        self.assertIn("MAX_UPLOAD_BODY_BYTES = 30 * 1024 * 1024", js)
        self.assertEqual(da.MAX_DUMP_POST_BYTES, 30 * 1024 * 1024)
        exts = set(re.findall(r'^\s+([a-z]+): "(?:image|text|application)/', js.split("ATTACHMENT_MIME")[1].split("}));")[0], re.M))
        self.assertEqual({"." + e for e in exts}, set(da.ALLOWED_UPLOAD_EXTS))


class RecipeContractTests(unittest.TestCase):
    def test_recipe_references_real_files_and_sections(self):
        recipe = (HERDR / "RECIPE.md").read_text(encoding="utf-8")
        for heading in ("# Steer", "## What you see", "## How it behaves", "## Install", "## Configuration & security",
                        "## Keyboard shortcuts", "## Built from", "## Watch out", "## Done when"):
            self.assertIn(heading, recipe)
        refs = set(re.findall(r"`((?:mods|layouts)/[A-Za-z0-9_./-]+\.(?:js|json|svg))`", recipe))
        refs |= {"keys.json"} if "`keys.json`" in recipe else set()
        self.assertGreater(len(refs), 10)
        for ref in sorted(refs):
            self.assertTrue((HERDR / ref).exists(), f"RECIPE.md references missing file {ref}")
        for f in ("media.js", "lightbox.js", "attachments.js"):
            self.assertIn(f"mods/steer/{f}", recipe)
        # preview.png is a real capture, never a fake image: either it exists, or the recipe says how to shoot it.
        if not (HERDR / "preview.png").exists():
            self.assertIn("herdr-app shot", recipe)
            self.assertIn("preview.png", recipe)
        self.assertIn('herdr-app do layout.switch \'{"name":"steer"}\'', recipe)
        self.assertIn("ctrl-shift-l", recipe)
        self.assertIn("herdr-app check", recipe)
        self.assertIn("--demo", recipe)

    def test_design_doc_has_slice3_contracts(self):
        design = (ROOT / "docs" / "DESIGN.md").read_text(encoding="utf-8")
        for needle in ("## 15. Media Gallery & Lightbox", "## 16. Attachments", "data/steer/media/<origin-hash>",
                       "8 MiB", "0.92", "data_b64"):
            self.assertIn(needle, design)


if __name__ == "__main__":
    unittest.main()
