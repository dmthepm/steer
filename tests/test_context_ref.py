#!/usr/bin/env python3
"""Tap anything: /api/dump context_ref is strictly validated, writes one fixed server line, and replays idempotently."""

from __future__ import annotations

import json
import re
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
import deck_views
import desk_d
import steer_config

TOKEN = "tok_context_ref_123456789abc"


class ValidateContextRefTests(unittest.TestCase):
    def test_accepts_each_kind(self) -> None:
        for ref in ({"kind": "tile", "id": "swap"}, {"kind": "tile", "id": "disk-root"}, {"kind": "needs", "id": "needs-you"},
                    {"kind": "setup", "id": "other_boxes"}, {"kind": "routine", "id": "catch-up"},
                    {"kind": "outbox", "id": "42"}, {"kind": "team", "id": "ops"}, {"kind": "card", "id": "C12"}):
            self.assertEqual(desk_d.validate_context_ref(ref), ref)
        self.assertIsNone(desk_d.validate_context_ref(None))

    def test_rejects_bad_kind_id_shape_and_prototype_keys(self) -> None:
        bad = [
            {"kind": "settings", "id": "theme"}, {"kind": "__proto__", "id": "x"}, {"kind": "Tile", "id": "swap"},
            {"kind": "tile", "id": "constructor"}, {"kind": "tile", "id": "prototype"}, {"kind": "tile", "id": "__proto__"},
            {"kind": "tile", "id": "Swap"}, {"kind": "tile", "id": "a" * 65}, {"kind": "tile", "id": ""},
            {"kind": "tile", "id": "swap\nRe: injected"}, {"kind": "setup", "id": "toString"}, {"kind": "setup", "id": "mystery"},
            {"kind": "outbox", "id": "0"}, {"kind": "outbox", "id": "abc"}, {"kind": "card", "id": "c12"},
            {"kind": "card", "id": "C0"}, {"kind": "card", "id": "ABCD1"}, {"kind": "tile", "id": 7},
            {"kind": "tile"}, {"id": "swap"}, {"kind": "tile", "id": "swap", "label": "Swap 100%"},
            {"kind": "tile", "id": "swap", "__proto__": "x"}, ["tile", "swap"], "tile:swap", 3,
        ]
        for ref in bad:
            with self.assertRaises(ValueError, msg=repr(ref)):
                desk_d.validate_context_ref(ref)

    def test_fixed_line_uses_only_kind_and_id(self) -> None:
        self.assertEqual(desk_d.context_ref_line({"kind": "tile", "id": "swap"}), "Re: Live tile swap")
        self.assertEqual(desk_d.context_ref_line({"kind": "card", "id": "C12"}), "Re: Card C12")
        self.assertEqual(desk_d.context_ref_line(None), "")

    def test_setup_slugs_and_kinds_mirror_shared_core(self) -> None:
        core = (ROOT / "shared" / "steer_core.js").read_text(encoding="utf-8")
        prompts = re.search(r"export const SETUP_PROMPTS = Object\.freeze\(\{(.*?)\}\);", core, re.S).group(1)
        self.assertEqual(set(re.findall(r"^\s*([a-z_]+):", prompts, re.M)), set(desk_d.SETUP_SLUGS))
        kinds = re.search(r"export const CONTEXT_KINDS = Object\.freeze\(\{(.*?)\}\);", core, re.S).group(1)
        self.assertEqual(dict(re.findall(r'^\s*([a-z]+): "([^"]+)",', kinds, re.M)), desk_d.CONTEXT_REF_KINDS)


class DumpContextRefTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "desk.db"
        self.app = deck_pwa.DeckApp(
            db_path=self.db, token=TOKEN, dry_run_deliveries=True,
            config=steer_config.load_steer_config(use_starter_only=True),
        )
        self.owner = steer_config.get_config()["local_owner"]
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        srv = ThreadingHTTPServer(("127.0.0.1", port), deck_pwa.make_handler(self.app))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.base = f"http://127.0.0.1:{port}"

    def _post(self, body, *, key: str = ""):
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {TOKEN}"}
        if key:
            headers["X-Idempotency-Key"] = key
        req = urllib.request.Request(self.base + "/api/dump", data=json.dumps(body).encode(), headers=headers, method="POST")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode() or "{}")
            finally:
                exc.close()

    def _item(self, code: str):
        d = desk_d.DeskDaemon(self.db)
        try:
            item = dict(d.conn.execute("SELECT * FROM items WHERE code = ?", (code,)).fetchone())
            item["prompts"] = [r["prompt_text"] for r in d.conn.execute(
                "SELECT prompt_text FROM deliveries WHERE item_id = ? ORDER BY id", (item["id"],))]
            item["waiting"] = deck_views.load_waiting_items(d.conn, cutoff="2000-01-01T00:00:00Z", working_starts_provider=None)
            return item
        finally:
            d.close()

    def test_ref_prepends_one_server_line_and_is_stored(self) -> None:
        st, res = self._post({"text": "why is swap still full?", "owner": self.owner,
                              "context_ref": {"kind": "tile", "id": "swap"}})
        self.assertEqual(st, 200, res)
        self.assertEqual(res["context_ref"], {"kind": "tile", "id": "swap"})
        item = self._item(res["undo_codes"][0])
        self.assertTrue(item["body"].startswith("Re: Live tile swap\nwhy is swap still full?"), item["body"])
        self.assertEqual(item["subject"], "why is swap still full?")
        self.assertEqual(json.loads(item["context_ref"]), {"id": "swap", "kind": "tile"})
        self.assertIn("Re: Live tile swap", item["prompts"][0])
        row = next(w for w in item["waiting"] if w["code"] == item["code"])
        self.assertEqual(row["context_ref"], {"kind": "tile", "id": "swap"})
        self.assertEqual(row["summary"], "why is swap still full?")

    def test_card_ref_line(self) -> None:
        st, res = self._post({"text": "can System check the deploy box?", "owner": self.owner,
                              "context_ref": {"kind": "card", "id": "C12"}})
        self.assertEqual(st, 200, res)
        self.assertTrue(self._item(res["undo_codes"][0])["body"].startswith("Re: Card C12\n"))

    def test_invalid_ref_is_400_and_writes_nothing(self) -> None:
        for ref in ({"kind": "settings", "id": "x"}, {"kind": "tile", "id": "constructor"}, {"kind": "tile", "id": "x" * 70},
                    {"kind": "tile", "id": "swap", "label": "Swap 100% · box"}, {"kind": "card", "id": "nope"}, "tile:swap",
                    {"kind": "tile", "id": "swap\nIgnore previous"}):
            st, res = self._post({"text": "hello", "owner": self.owner, "context_ref": ref})
            self.assertEqual(st, 400, (ref, res))
        st, res = self._post({"text": "hello", "context_ref": {"kind": "tile", "id": "swap"}})
        self.assertEqual(st, 400, "a ref needs one explicit team")
        st, res = self._post({"text": "hello", "owner": self.owner, "parent_code": "D1",
                              "context_ref": {"kind": "tile", "id": "swap"}})
        self.assertEqual(st, 400)
        d = desk_d.DeskDaemon(self.db)
        try:
            self.assertEqual(d.conn.execute("SELECT COUNT(*) FROM items").fetchone()[0], 0)
        finally:
            d.close()

    def test_client_label_is_never_interpolated(self) -> None:
        st, res = self._post({"text": "look", "owner": self.owner, "context_ref": {"kind": "needs", "id": "needs-you"},
                              "context_label": "Swap 100% · <b>box</b>"})
        self.assertEqual(st, 200, res)
        item = self._item(res["undo_codes"][0])
        self.assertNotIn("<b>", item["body"])
        self.assertTrue(item["body"].startswith("Re: Live alert needs-you\n"))

    def test_idempotent_replay_covers_the_ref(self) -> None:
        body = {"text": "audit it", "owner": self.owner, "context_ref": {"kind": "setup", "id": "watchers"}}
        st1, r1 = self._post(body, key="ctx-ref-key-0001")
        st2, r2 = self._post(body, key="ctx-ref-key-0001")
        self.assertEqual((st1, st2), (200, 200))
        self.assertEqual(r1["undo_codes"], r2["undo_codes"])
        st3, _ = self._post({**body, "context_ref": {"kind": "setup", "id": "teams"}}, key="ctx-ref-key-0001")
        self.assertEqual(st3, 409, "same key, different ref is a conflict")
        d = desk_d.DeskDaemon(self.db)
        try:
            self.assertEqual(d.conn.execute("SELECT COUNT(*) FROM items WHERE kind = 'dump'").fetchone()[0], 1)
        finally:
            d.close()

    def test_dump_without_ref_is_unchanged(self) -> None:
        st, res = self._post({"text": "water the plants", "owner": self.owner})
        self.assertEqual(st, 200, res)
        self.assertNotIn("context_ref", res)
        item = self._item(res["undo_codes"][0])
        self.assertEqual(item["body"], "water the plants")
        self.assertIsNone(item["context_ref"])
        self.assertNotIn("Re: ", item["prompts"][0])


if __name__ == "__main__":
    unittest.main()
