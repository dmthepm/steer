#!/usr/bin/env python3
"""`steer visual render` height and browser isolation, compact attachment previews, `steer owed --remote`, `steer -V`."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import os
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_pwa
import desk_d
import steer_cli
import steer_config

PAGE = '<!doctype html><html><head><meta name="viewport" content="width=390"></head><body>x</body></html>'
PNG_HEAD = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0d" + b"IHDR"


def fake_png(height: int) -> bytes:
    return PNG_HEAD + struct.pack(">II", 1170, height * 3) + b"\x08\x06\x00\x00\x00" + b"\x00" * 4


class CliCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db_path = self.root / "desk.db"
        (self.root / "snaps").mkdir()

    def cli(self, argv, **kwargs):
        out, err = io.StringIO(), io.StringIO()
        kwargs = {"override_user": steer_cli.OPERATOR_USERNAME, "snapshot_base_dir": self.root / "snaps",
                  "db_path": self.db_path, **kwargs}
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = steer_cli.main(argv, **kwargs)
        return rc, out.getvalue(), err.getvalue()


class RenderTests(CliCase):
    def setUp(self) -> None:
        super().setUp()
        self.page = self.root / "v.html"
        self.page.write_text(PAGE)
        self.out = self.root / "v.png"
        self.calls = []
        patcher = mock.patch.object(steer_cli, "assert_offline_isolation_supported", return_value=(0, 0))
        patcher.start()
        self.addCleanup(patcher.stop)

    def render(self, content_height, *extra, grows=False):
        """Render with a stand-in browser whose page is `content_height` px tall (or always taller than its window)."""
        def runner(cmd, **kw):
            self.calls.append((cmd, kw))
            if "--dump-dom" in cmd:
                markup = (Path(kw["env"]["XDG_CONFIG_HOME"]).parent / "measure.html").read_text()
                frame = int(markup.split("height:")[1].split("px")[0])
                shown = max(frame, frame * 2 if grows else content_height)
                return subprocess.CompletedProcess(cmd, 0, stdout=f'<html data-steer-height="{shown}">', stderr="")
            size = next(a for a in cmd if a.startswith("--window-size=390,"))
            shot = next(a for a in cmd if a.startswith("--screenshot="))
            Path(shot.split("=", 1)[1]).write_bytes(fake_png(int(size.split(",")[1])))
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        return self.cli(["visual", "render", str(self.page), "--out", str(self.out), "--json", *extra],
                        runner=runner, chrome_bin="fake-chrome")

    def test_every_browser_run_ignores_the_personal_browser_settings(self) -> None:
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "/personal/config", "KEEP_ME": "1"}):
            rc, out, _ = self.render(300)
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.calls), 2)
        for cmd, kw in self.calls:
            home = kw["env"]["XDG_CONFIG_HOME"]
            self.assertTrue(Path(home).parent.name.startswith("steer-render-"), home)
            self.assertIn(f"--user-data-dir={Path(home).parent}/chrome-profile", cmd)
            self.assertEqual(kw["env"]["KEEP_ME"], "1")
            self.assertFalse(Path(home).exists(), "the private folder is gone afterwards")

    def test_a_browser_that_hangs_is_one_plain_line(self) -> None:
        def hang(cmd, **kw):
            raise subprocess.TimeoutExpired(cmd, kw["timeout"])

        rc, out, err = self.cli(["visual", "render", str(self.page), "--out", str(self.out)], runner=hang,
                                chrome_bin="fake-chrome")
        self.assertEqual((rc, out), (1, ""))
        self.assertEqual(len(err.splitlines()), 1, err)
        self.assertIn("steer error: the browser did not finish within 30 seconds", err)
        self.assertNotIn("Traceback", err)
        self.assertFalse(self.out.exists())

    def test_a_tall_page_is_captured_whole_and_a_short_one_keeps_the_default(self) -> None:
        rc, out, _ = self.render(1501)
        self.assertEqual((rc, json.loads(out)["height"], json.loads(out)["png"]["height"]), (0, 1501, 4503))
        rc, out, _ = self.render(200)
        self.assertEqual((rc, json.loads(out)["height"]), (0, 640))

    def test_a_height_that_cuts_the_page_off_is_refused_and_names_the_one_that_fits(self) -> None:
        rc, out, _ = self.render(1501, "--height", "640")
        self.assertEqual(rc, 1)
        self.assertIn("pass --height 1501", json.loads(out)["error"])
        self.assertFalse(self.out.exists())
        rc, out, _ = self.render(1501, "--height", "1600")
        self.assertEqual((rc, json.loads(out)["height"]), (0, 1600))

    def test_a_page_no_height_can_show_is_refused(self) -> None:
        rc, out, _ = self.render(4001)
        self.assertEqual(rc, 1)
        self.assertIn("4001px tall and a visual can be at most 4000px", json.loads(out)["error"])
        rc, out, _ = self.render(0, grows=True)
        self.assertEqual(rc, 1)
        self.assertFalse(self.out.exists())

    def test_a_page_that_cannot_be_measured_is_not_rendered(self) -> None:
        def mute(cmd, **kw):
            return subprocess.CompletedProcess(cmd, 0, stdout="<html>", stderr="")

        rc, _, err = self.cli(["visual", "render", str(self.page), "--out", str(self.out)], runner=mute,
                              chrome_bin="fake-chrome")
        self.assertEqual(rc, 1)
        self.assertIn("could not measure how tall the page is", err)

    def test_page_text_cannot_fake_the_measurement(self) -> None:
        self.assertIsNone(steer_cli._MEASURED_HEIGHT_RE.search(
            '<html><script>f.srcdoc="\\u003chtml data-steer-height=\\"1\\">"</script>'))


class RealBrowserTests(CliCase):
    """The measurement against a real browser, where this machine has one and can isolate it."""

    def test_real_heights(self) -> None:
        try:
            steer_cli.assert_offline_isolation_supported()
            steer_cli.find_chrome_binary()
        except steer_cli.SteerError as exc:
            self.skipTest(str(exc))
        page = self.root / "tall.html"
        page.write_text(PAGE.replace("x</body>", '<div style="height:1500px">x</div></body>')
                        .replace("</head>", "<style>body{margin:0}</style></head>"))
        svg = self.root / "tall.svg"
        svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 390 900"><rect width="390" height="900"/></svg>')
        for source, want in ((page, 1500), (svg, 900)):
            with self.subTest(source=source.name):
                rc, out, err = self.cli(["visual", "render", str(source), "--out", str(self.root / "o.png"), "--json"])
                self.assertEqual(rc, 0, err + out)
                self.assertEqual((json.loads(out)["height"], json.loads(out)["png"]["height"]), (want, want * 3))


class DryRunAttachmentTests(CliCase):
    def setUp(self) -> None:
        super().setUp()
        self.raw = fake_png(400) + os.urandom(60_000)
        self.shot = self.root / "shot.png"
        self.shot.write_bytes(self.raw)
        self.want = {"filename": "shot.png", "size_bytes": len(self.raw),
                     "sha256": hashlib.sha256(self.raw).hexdigest(), "mime": "image/png"}
        self.verbs = {
            "ask": ["ask", "--subject", "Ship the new header?", "--body", "It is ready to go out.",
                    "--context", "## Why\n- Status: Ready", "--opt", "A:Ship|Goes out now|rec", "--opt", "B:Hold|Wait"],
            "notice": ["notice", "--subject", "Header shipped", "--body", "The new header is live for everyone."],
            "action": ["action", "--subject", "Check the header", "--step", "Open the page"],
        }

    def test_a_preview_names_the_file_and_never_prints_its_bytes(self) -> None:
        blob = base64.b64encode(self.raw).decode()
        for verb, argv in self.verbs.items():
            for extra in (["--dry-run"], ["--dry-run", "--json"], []):
                with self.subTest(verb=verb, extra=extra):
                    rc, out, err = self.cli([*argv, "--attach", str(self.shot), *extra])
                    self.assertEqual(rc, 0, err + out)
                    doc = json.loads(out)
                    card = doc.get("card", doc)
                    self.assertEqual(card["attachments"], [self.want])
                    self.assertNotIn(blob[:200], out)
                    self.assertNotIn("_b64", out)
                    self.assertLess(len(out), 4000)

    def test_an_attached_page_or_several_images_are_summarized_too(self) -> None:
        page = self.root / "v.html"
        page.write_text(PAGE.replace("x</body>", f'<img alt="" src="data:image/png;base64,{base64.b64encode(self.raw).decode()}"></body>'))
        other = self.root / "two.png"
        other.write_bytes(self.raw)
        rc, out, err = self.cli([*self.verbs["notice"], "--dry-run", "--json", "--attach", str(page), "--attach",
                                 str(self.shot), "--attach", str(other)])
        self.assertEqual(rc, 0, err + out)
        self.assertEqual([a["filename"] for a in json.loads(out)["card"]["attachments"]], ["v.html", "shot.png", "two.png"])
        self.assertNotIn("base64", out)

    def test_the_exported_and_the_sent_card_keep_the_file(self) -> None:
        export = self.root / "card.json"
        rc, _, err = self.cli([*self.verbs["notice"], "--attach", str(self.shot), "--out", str(export)])
        self.assertEqual(rc, 0, err)
        self.assertEqual(base64.b64decode(json.loads(export.read_text())["image_b64"]), self.raw)
        sent = []
        with mock.patch.object(steer_cli, "send_via_business_gate",
                               side_effect=lambda card, **kw: sent.append(dict(card)) or {"transport": "prompt-platform"}):
            biz = sorted(steer_cli.ALLOWLISTED_BUSINESSES)[0]
            rc, out, err = self.cli([*self.verbs["notice"], "--attach", str(self.shot), "--send", "--json"],
                                    override_user=f"{biz}-agent")
        self.assertEqual(rc, 0, err + out)
        self.assertEqual(base64.b64decode(sent[0]["image_b64"]), self.raw)
        self.assertNotIn("attachments", sent[0])


class OwedRemoteTests(CliCase):
    TOKEN = "tok_owed_remote_test_123456789"

    def setUp(self) -> None:
        super().setUp()
        d = desk_d.DeskDaemon(self.db_path)
        try:
            self.codes = {owner: d.create_item(owner=owner, subject=f"Pick for {owner}", body="Which one?",
                                               options=[{"key": "A", "label": "One"}])["code"]
                          for owner in ("ops", "product")}
        finally:
            d.close()
        app = deck_pwa.DeckApp(db_path=self.db_path, token=self.TOKEN, dry_run_deliveries=True, demo_mode=False,
                               config=steer_config.load_steer_config(use_starter_only=True))
        srv = ThreadingHTTPServer(("127.0.0.1", 0), deck_pwa.make_handler(app))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.token_file = self.root / "tok"
        self.token_file.write_text(self.TOKEN)
        self.token_file.chmod(0o600)
        self.home = self.root / "herdr"
        self.home.mkdir(mode=0o700)
        self.url = f"http://127.0.0.1:{srv.server_address[1]}"
        self.flags = ["--url", self.url, "--token-file", str(self.token_file)]

    def remote(self, *argv, **kw):
        return self.cli(["owed", *argv], override_user="remote-laptop", herdr_app_home=self.home, **kw)

    def test_the_remote_list_is_the_local_list(self) -> None:
        rc, out, err = self.remote(*self.flags, "--json")
        self.assertEqual(rc, 0, err + out)
        remote = json.loads(out)
        rc, out, _ = self.cli(["owed", "--db", str(self.db_path), "--json"])
        local = json.loads(out)
        self.assertEqual((remote["source"], local["source"]), ("remote", "desk.db"))
        for key in ("on_operator", "owed", "closed_24h"):
            strip = [{k: v for k, v in r.items() if k != "age_seconds"} for r in remote[key]]
            self.assertEqual(strip, [{k: v for k, v in r.items() if k != "age_seconds"} for r in local[key]])
        self.assertEqual({r["code"] for r in remote["on_operator"]}, set(self.codes.values()))
        rc, out, _ = self.remote(*self.flags)
        self.assertEqual(rc, 0)
        self.assertIn(self.codes["ops"], out)

    def test_remote_uses_the_saved_server_like_the_other_verbs(self) -> None:
        cfg = self.home / "steer.json"
        cfg.write_text(json.dumps({"url": self.url}))
        cfg.chmod(0o600)
        rc, out, err = self.remote("--remote", "--token-file", str(self.token_file), "--json")
        self.assertEqual(rc, 0, err + out)
        self.assertEqual(json.loads(out)["source"], "remote")

    def test_one_workspace_an_unknown_one_and_no_sign_in(self) -> None:
        rc, out, err = self.remote(*self.flags, "--workspace", "ops", "--json")
        self.assertEqual(rc, 0, err + out)
        self.assertEqual([r["code"] for r in json.loads(out)["on_operator"]], [self.codes["ops"]])
        rc, out, _ = self.remote(*self.flags, "--workspace", "nowhere", "--json")
        self.assertEqual(rc, 1)
        self.assertIn("unknown workspace", json.loads(out)["error"])
        no_keyring = lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")  # noqa: E731
        rc, _, err = self.remote("--url", self.url, runner=no_keyring)
        self.assertEqual(rc, 1)
        self.assertIn("no bearer token found", err)

    def test_a_workspace_account_a_local_db_and_an_older_server_are_plain_refusals(self) -> None:
        biz = sorted(steer_cli.ALLOWLISTED_BUSINESSES)[0]
        rc, _, err = self.cli(["owed", *self.flags], override_user=f"{biz}-agent")
        self.assertEqual(rc, 1)
        self.assertIn("workspace users cannot use remote", err)
        rc, _, err = self.remote(*self.flags, "--db", str(self.db_path))
        self.assertEqual(rc, 1)
        with mock.patch.object(steer_cli, "remote_get_json", side_effect=steer_cli.SteerError("remote not found (404): x")):
            rc, _, err = self.remote(*self.flags)
        self.assertEqual(rc, 1)
        self.assertIn("update it first", err)


class VersionFlagTests(CliCase):
    def test_both_flags_print_what_the_verb_prints(self) -> None:
        with mock.patch.object(steer_cli, "installed_version", return_value="v9.8.7"):
            _, want, _ = self.cli(["version"])
            for flag in ("--version", "-V"):
                with self.subTest(flag=flag):
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as stop:
                        steer_cli.main([flag])
                    self.assertEqual((stop.exception.code, out.getvalue()), (0, want))
        self.assertEqual(want, "Steer v9.8.7\n")


if __name__ == "__main__":
    unittest.main()
