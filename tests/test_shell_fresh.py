#!/usr/bin/env python3
"""D455: the server names the shell it serves, on the page and on every state answer.

A phone that only ever resumed Steer kept painting the CSS and JS it loaded before an install (the D436
card head came back hours after its fix shipped). The page can only notice that if the served index.html
carries the name of its own shell and each state answer carries the name of the one on disk now.
tests/test_resume_shell_and_detail_nav.mjs drives the reload itself in a browser; this pins the two server
ends and the shape of the client's one guard.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_pwa
import demo_mode
import static_assets
import steer_config

STAMP_RE = re.compile(r'<html lang="en" data-shell="([0-9a-f]{16})">')


def _copy_shell(dest: Path) -> Path:
    shutil.copytree(ROOT / "static", dest / "static")
    shutil.copytree(ROOT / "shared", dest / "shared")
    return dest / "static"


def _touch_later(path: Path, text: str) -> None:
    """Rewrite a file as an install does: new bytes, and an mtime the stat signature can tell apart."""
    before = path.stat().st_mtime_ns
    path.write_text(text, encoding="utf-8")
    os.utime(path, ns=(before + 2_000_000_000, before + 2_000_000_000))


class ShellRevTests(unittest.TestCase):
    def test_rev_names_the_files_on_disk_and_follows_every_one_of_them(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            static = _copy_shell(Path(td))
            first = static_assets.shell_rev(base_dir=static)
            self.assertRegex(first, static_assets.SHELL_REV_RE)
            self.assertEqual(first, static_assets.shell_rev(base_dir=static, shared_dir=Path(td) / "shared"))
            self.assertEqual(first, static_assets.shell_rev(base_dir=static), "unchanged files keep their name")

            seen = {first}
            for rel in ("css/components.css", "css/tokens.css", "js/deck.js", "js/theme_boot.js", "index.html"):
                target = static / rel
                _touch_later(target, target.read_text(encoding="utf-8") + "\n/* d455 */\n")
                rev = static_assets.shell_rev(base_dir=static)
                self.assertNotIn(rev, seen, f"{rel} changed but the shell kept an old name")
                seen.add(rev)
            core = Path(td) / "shared" / "steer_core.js"
            _touch_later(core, core.read_text(encoding="utf-8") + "\n// d455\n")
            self.assertNotIn(static_assets.shell_rev(base_dir=static), seen, "the shared core is part of the shell")

    def test_same_bytes_have_the_same_name_in_another_folder(self) -> None:
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            self.assertEqual(
                static_assets.shell_rev(base_dir=_copy_shell(Path(a))),
                static_assets.shell_rev(base_dir=_copy_shell(Path(b))),
            )

    def test_unreadable_shell_has_no_name_and_no_stamp(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            static = _copy_shell(Path(td))
            (static / "js" / "deck.js").unlink()
            self.assertEqual(static_assets.shell_rev(base_dir=static), "")
            html = static_assets.render_index_html({"workspaces": []}, base_dir=static).decode("utf-8")
            self.assertIn('<html lang="en">', html)
            self.assertNotIn("data-shell", html)

    def test_served_page_is_stamped_with_the_name_the_state_answer_gives(self) -> None:
        self.assertNotIn("data-shell", (ROOT / "static" / "index.html").read_text(encoding="utf-8"),
                         "the stamp is written at serve time, never committed")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            static = _copy_shell(root)
            db_path = root / "demo.db"
            demo_mode.seed_demo_workspace(db_path, root / "assets", root / "balance-deck" / "deck.json")
            app = deck_pwa.DeckApp(db_path, demo_mode=True, static_dir=static,
                                   config=steer_config.load_steer_config(use_starter_only=True))

            def stamp() -> str:
                page = static_assets.render_index_html(app.config, base_dir=app.static_dir).decode("utf-8")
                found = STAMP_RE.search(page)
                self.assertIsNotNone(found, "index.html is served without its shell stamp")
                return found.group(1)

            before = stamp()
            self.assertEqual(app.get_state()["shell_rev"], before)

            # An install lands new CSS while a page is still open: the next answer names the new shell.
            css = static / "css" / "components.css"
            _touch_later(css, css.read_text(encoding="utf-8") + "\n:root { --d455-probe: 1; }\n")
            after = app.get_state()["shell_rev"]
            self.assertRegex(after, static_assets.SHELL_REV_RE)
            self.assertNotEqual(after, before, "the open page could never learn its shell is out of date")
            self.assertEqual(stamp(), after, "a fresh load carries the new name, so it does not reload again")

    def test_loopback_demo_serves_the_stamp_and_the_state_field(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db_path = root / "demo.db"
            demo_mode.seed_demo_workspace(db_path, root / "assets", root / "balance-deck" / "deck.json")
            srv = deck_pwa.run_server(host="127.0.0.1", port=0, db_path=db_path, demo_mode=True,
                                      config=steer_config.load_steer_config(use_starter_only=True))
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                base = f"http://127.0.0.1:{srv.server_address[1]}"
                with urllib.request.urlopen(f"{base}/") as r:
                    found = STAMP_RE.search(r.read().decode("utf-8"))
                self.assertIsNotNone(found)
                with urllib.request.urlopen(f"{base}/api/state") as r:
                    state = json.loads(r.read().decode("utf-8"))
                self.assertEqual(state["shell_rev"], found.group(1))
                self.assertEqual(state["shell_rev"], static_assets.shell_rev())
            finally:
                srv.shutdown()
                srv.server_close()

    def test_client_reloads_only_on_a_quiet_return_and_once_per_loaded_shell(self) -> None:
        api_js = (ROOT / "static" / "js" / "api.js").read_text(encoding="utf-8")
        self.assertIn("  if (!fromCache) noteServerShell(data.shell_rev);\n", api_js,
                      "only a live answer may name the server's shell (a cached deck carries an old one)")
        resume = api_js[api_js.index("async function handleForegroundResume("):]
        self.assertIn("shellReturnQuiet = true;", resume[:resume.index("\n}\n")], "a return to the app opens the one quiet window")
        # noteServerShell decides; spendShellReload (shared with D441's stale-file notice) keeps the marks and reloads.
        body = api_js[api_js.index("function noteServerShell(rev, warmed = false) {"):]
        body = body[:body.index("\n}\n", body.index("function spendShellReload(mine, rev) {")) + 3]
        self.assertIn("shellReturnQuiet = false;", body, "one answer per return decides, later polls do not")
        self.assertEqual(body.count("location.reload()"), 1)
        self.assertLess(body.index("!steerAtRest()"), body.index("spendShellReload(mine, rev);"))
        # The attempt is bound to the shell this page LOADED (never to the one the server names), and the busy
        # check comes before the attempt is spent, so a hold costs nothing.
        self.assertIn('const mine = document.documentElement?.getAttribute?.("data-shell") || "";', body)
        self.assertIn("sessionStorage.getItem(SHELL_TRIED_FROM_KEY) === mine", body, "one attempt per loaded shell")
        self.assertNotIn("SHELL_TRIED_FROM_KEY, rev", body, "the server's next name must not buy another reload")
        self.assertLess(body.index("!steerAtRest()"), body.index("sessionStorage.setItem(SHELL_TRIED_FROM_KEY, mine)"))
        self.assertLess(body.index("sessionStorage.setItem(SHELL_TRIED_FROM_KEY, mine)"), body.index("location.reload()"))
        self.assertIn("} catch (_) { return; }", body, "no storage, no reload: the attempt could not be remembered")

    def test_one_guard_names_every_surface_and_every_unsent_draft(self) -> None:
        api_js = (ROOT / "static" / "js" / "api.js").read_text(encoding="utf-8")
        self.assertIn("function steerAtRest() { return !steerBusyReason(); }", api_js)
        guard = api_js[api_js.index("const STEER_OPEN_SURFACES = ["):api_js.index("function steerAtRest()")]
        # Every full-screen page, sheet and backdrop index.html ships is one of the classes the guard reads.
        index = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        overlays = re.findall(r'<div class="([^"]+)" id="(\w+(?:Page|Sheet|Backdrop)|lightbox)"', index)
        self.assertEqual(sorted(i for _c, i in overlays), ["balanceSheet", "detailPage", "lightbox", "mixSheet",
                                                         "readerPage", "routinePage", "settingsSheet", "snoozeBackdrop", "sysPage", "youPage"])
        for classes, el_id in overlays:
            hit = [c for c in classes.split() if f".{c}.open" in guard or f".{c}:not([hidden])" in guard]
            self.assertTrue(hit, f"#{el_id} ({classes}) can be open while the guard says the deck is at rest")
        for needle in (".composer-dock.ctx-dock", ".composer-dock.is-expanded",  # reply / contextual dock, Home expanded
                       "dumpLinks.length", "dumpAttachments.length", "dumpOwnerUserSet",  # Home draft and its team
                       "any(steerAttachments)", "any(steerLinks)", "ctxFiles.values()",  # closed docks keep these in memory
                       "any(_cancelledFollowUpDrafts)", "inFlightCodes.size", "_pendingUndoables.size",
                       "teamPriorityEdit"):  # a team priority being typed, saved or retried
            self.assertIn(needle, guard)
        # A picked file is in no draft until its read ends: the one shared read entry counts it before anything
        # is awaited and gives the count back however the read ends, and the guard holds while the count is up.
        self.assertIn('if (attachmentReadsPending > 0) return "reading";', guard)
        helpers = (ROOT / "static" / "js" / "ui_helpers.js").read_text(encoding="utf-8")
        entry = helpers[helpers.index("function readDumpFiles(fileList, attachments) {"):]
        entry = entry[:entry.index("\n}\n")]
        self.assertLess(entry.index("attachmentReadsPending++;"), entry.index("attachmentReads.get(attachments)"),
                        "the read is counted before it is queued behind the dock's earlier reads")
        self.assertIn(".finally(() => { attachmentReadsPending--; })", entry, "a read that fails gives its count back")
        self.assertEqual(helpers.count("attachmentReadsPending++"), 1)
        self.assertEqual(helpers.count("attachmentReadsPending--"), 1)
        self.assertEqual(len(re.findall(r"\b_readDumpFiles\(", helpers)), 2, "every file read goes through the counted entry")
        self.assertIn('return "unknown";', guard, "a check that throws must hold the page, not release it")
        self.assertIn("input:not([type=checkbox]", guard,
                      "the hidden haptic switch keeps focus after a tap in Chrome; it is not a keyboard")


if __name__ == "__main__":
    unittest.main()
