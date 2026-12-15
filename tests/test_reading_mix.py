#!/usr/bin/env python3
"""Tests for Queue-Zero Mix weights, fail-closed feed_items.json stash, feed_votes, and demo seed."""

from __future__ import annotations

import datetime as dt
import contextlib
import json
import sqlite3
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import balance_deck
import deck_pwa
import demo_mode
import desk_d
import mix_photos
import steer_config


class ReadingMixBackendTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="steer-reading-mix-")
        self.root = Path(self.tmp.name).resolve()
        self.db_path = self.root / "desk.db"
        self.feed_path = self.root / "feed_items.json"
        self.token = "mix-test-token-123456"
        self.now = [dt.datetime(2026, 12, 8, 20, 0, tzinfo=dt.timezone.utc)]
        self.clock = lambda: self.now[0]

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _write_feed(self, payload: object, mode: int = 0o600) -> None:
        self.feed_path.write_text(json.dumps(payload), encoding="utf-8")
        os.chmod(self.feed_path, mode)

    def test_mix_validation_and_persistence_in_meta(self) -> None:
        d = desk_d.DeskDaemon(db_path=self.db_path, now_fn=self.clock)
        try:
            self.assertEqual(d.get_queue_zero_mix(), {"balance": 100, "news": 0, "photos": 0})
            saved = d.set_queue_zero_mix({"balance": 70, "news": 30, "photos": 0})
            self.assertEqual(saved, {"balance": 70, "news": 30, "photos": 0})
            self.assertEqual(d.get_queue_zero_mix(), {"balance": 70, "news": 30, "photos": 0})

            for bad in (
                {"balance": 60, "news": 30, "photos": 0},          # sum != 100
                {"balance": 110, "news": -10, "photos": 0},        # negative / >100
                {"balance": True, "news": 99, "photos": 0},        # bool rejected
                {"balance": 70.0, "news": 30.0, "photos": 0.0},    # float rejected
                {"balance": 70, "news": 30},                       # missing key
                {"balance": 70, "news": 30, "photos": 0, "x": 0},  # extra key
                "70/30/0",
            ):
                with self.assertRaises(ValueError, msg=f"expected rejection for {bad!r}"):
                    d.set_queue_zero_mix(bad)

            # Corrupt meta row fails closed to 100/0/0
            with d.conn:
                d.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('queue_zero_mix', '{broken')")
            self.assertEqual(d.get_queue_zero_mix(), {"balance": 100, "news": 0, "photos": 0})
        finally:
            d.close()

    def test_feed_provenance_is_optional_bounded_and_validated(self) -> None:
        item = dict(id='story', kind='news', title='An essay', url='https://example.com/essay')
        legacy = balance_deck.parse_feed_items([item])[0]
        self.assertEqual((legacy['tier'], legacy['via']), ('', ''))
        for tier in ('pinned', 'discovery'):
            parsed = balance_deck.parse_feed_items([dict(item, tier=tier, via='  Hacker News  ')])[0]
            self.assertEqual((parsed['tier'], parsed['via']), (tier, 'Hacker News'))
        parsed = balance_deck.parse_feed_items([dict(item, tier='discovery', via='x' * 70)])[0]
        self.assertEqual(parsed['via'], 'x' * 60)
        for bad in ('unknown', None, 1, True, [], {}):
            self.assertEqual(balance_deck.parse_feed_items([dict(item, tier=bad)]), [])
        for bad in (1, True, [], {}):
            self.assertEqual(balance_deck.parse_feed_items([dict(item, via=bad)]), [])
        demo = balance_deck.parse_feed_items(demo_mode._demo_feed_items(self.clock()))
        self.assertEqual([it['tier'] for it in demo], ['pinned', 'discovery'])
        self.assertEqual(demo[1]['via'], 'Hacker News')

    def test_feed_items_fail_closed_on_missing_malformed_symlink_loose_mode_oversize_and_bad_urls(self) -> None:
        # 1. Missing file -> []
        self.assertEqual(balance_deck.read_feed_items(self.feed_path), [])

        # 2. Malformed JSON -> []
        self.feed_path.write_text("{not-json", encoding="utf-8")
        os.chmod(self.feed_path, 0o600)
        self.assertEqual(balance_deck.read_feed_items(self.feed_path), [])

        # 3. Symlink -> []
        real_file = self.root / "real_feed.json"
        real_file.write_text(json.dumps([
            {"id": "ok-1", "kind": "news", "title": "Good", "url": "https://example.org/a", "read_min": 5}
        ]), encoding="utf-8")
        os.chmod(real_file, 0o600)
        self.feed_path.unlink()
        self.feed_path.symlink_to(real_file)
        self.assertEqual(balance_deck.read_feed_items(self.feed_path), [])
        self.feed_path.unlink()

        # 4. World-writable file -> []
        self._write_feed([
            {"id": "ok-1", "kind": "news", "title": "Good", "url": "https://example.org/a", "read_min": 5}
        ], mode=0o666)
        self.assertEqual(balance_deck.read_feed_items(self.feed_path), [])

        # 5. Oversized > 4 MiB -> []
        self.feed_path.write_bytes(b" " * (balance_deck.FEED_ITEMS_MAX_BYTES + 128))
        os.chmod(self.feed_path, 0o600)
        self.assertEqual(balance_deck.read_feed_items(self.feed_path), [])

        # 6. Bad URL schemes & malformed entries dropped; valid entries preserved and capped at 200
        userinfo_url = "https://user:pass" + "@" + "example.org/secret"
        entries = [
            {"id": "js-xss", "kind": "news", "title": "XSS", "url": "javascript:alert(1)", "read_min": 3},
            {"id": "data-url", "kind": "news", "title": "Data", "url": "data:text/html,<script>1</script>", "read_min": 3},
            {"id": "file-url", "kind": "news", "title": "File", "url": "file:///etc/passwd", "read_min": 3},
            {"id": "userinfo", "kind": "news", "title": "Userinfo", "url": userinfo_url, "read_min": 3},
            {"id": "../escape", "kind": "news", "title": "Bad id", "url": "https://example.org/ok", "read_min": 3},
            {"id": "bad-kind", "kind": "video", "title": "Bad kind", "url": "https://example.org/ok", "read_min": 3},
            {"id": "good-article", "kind": "news", "title": "Clean story", "source": "Field Notes",
             "url": "https://example.org/story", "teaser": "Short summary.", "body_md": "# Hi\n\nBody.",
             "published_at": "2026-12-08T18:00:00Z", "read_min": 6, "tags": ["craft", "design"]},
            # Duplicate id ignored
            {"id": "good-article", "kind": "news", "title": "Duplicate", "url": "https://example.org/dup", "read_min": 2},
        ]
        for idx in range(210):
            entries.append({
                "id": f"extra-{idx:03d}", "kind": "news", "title": f"Extra {idx}",
                "url": f"https://example.org/e/{idx}", "read_min": 4,
            })
        self._write_feed({"schema": "feed-items.v1", "items": entries})
        parsed = balance_deck.read_feed_items(self.feed_path)
        self.assertEqual(len(parsed), balance_deck.FEED_ITEMS_MAX_COUNT)
        self.assertEqual(parsed[0]["id"], "good-article")
        self.assertEqual(parsed[0]["url"], "https://example.org/story")
        self.assertEqual(parsed[0]["tags"], ["craft", "design"])
        ids = {p["id"] for p in parsed}
        for rejected in ("js-xss", "data-url", "file-url", "userinfo", "../escape", "bad-kind"):
            self.assertNotIn(rejected, ids)

    def test_sanitize_feed_url_enforces_literal_authority_valid_ports_and_no_backslashes(self) -> None:
        # Clean http/https URLs with and without valid ports pass
        for good in (
            "https://example.org/story",
            "http://example.org:8080/path?q=1&b=2",
            "https://example.org:443/a#frag",
            "https://example.org:1/min-port",
            "https://example.org:65535/max-port",
            "https://[2001:db8::1]:8443/v6",
        ):
            self.assertEqual(balance_deck.sanitize_feed_url(good), good, f"expected valid: {good}")

        # Malformed ports, backslashes (raw & %5c/%5C), missing // authority, and userinfo fail closed
        userinfo_url = "https://user:pass" + "@" + "example.org/a"
        for bad in (
            "https://example.org:99999/high-port",
            "https://example.org:0/zero-port",
            "https://example.org:abc/alpha-port",
            "https://example.org:/empty-port",
            "https://example.org:80:80/double-port",
            "https://[2001:db8::1]:99999/v6-high",
            "https://[2001:db8::1]:/v6-empty",
            "https://example.org\\evil.com/path",
            "https://example.org/path%5csub",
            "https://example.org/path%5Csub",
            "https:example.org/no-slashes",
            "https:/example.org/one-slash",
            "//example.org/scheme-relative",
            userinfo_url,
            "javascript:alert(1)",
            "data:text/html,hi",
        ):
            self.assertIsNone(balance_deck.sanitize_feed_url(bad), f"expected rejection: {bad}")

    def test_http_endpoints_mix_feed_vote_and_state_exposure(self) -> None:
        self._write_feed({"schema": "feed-items.v1", "items": [
            {
                "id": "story-alpha",
                "kind": "news",
                "title": "Main street rebuilt",
                "source": "Field Notes",
                "url": "https://example.org/main-street",
                "teaser": "Two blocks went car-free.",
                "body_md": "## Section\n\nParagraph text.",
                "published_at": "2026-12-08T18:00:00Z",
                "read_min": 6,
                "tags": ["urbanism"],
            },
        ]})
        cfg = steer_config.load_steer_config(use_starter_only=True)
        app = deck_pwa.DeckApp(
            db_path=self.db_path, token=self.token, config=cfg, dry_run_deliveries=True, now_fn=self.clock,
        )
        srv = ThreadingHTTPServer(("127.0.0.1", 0), deck_pwa.make_handler(app))
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def _req(method: str, path: str, body: dict | None = None, auth: bool = True) -> tuple[int, dict]:
            headers = {"Content-Type": "application/json"}
            if auth:
                headers["Authorization"] = f"Bearer {self.token}"
            data = json.dumps(body).encode("utf-8") if body is not None else None
            req = urllib.request.Request(f"{base}{path}", data=data, headers=headers, method=method)
            try:
                with opener.open(req, timeout=5) as r:
                    return r.status, json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read().decode("utf-8"))

        try:
            # Unauthenticated POST /api/mix rejected
            st_unauth, _ = _req("POST", "/api/mix", {"balance": 70, "news": 30, "photos": 0}, auth=False)
            self.assertEqual(st_unauth, 401)

            # Invalid sum rejected with 400
            st_bad, _ = _req("POST", "/api/mix", {"balance": 80, "news": 30, "photos": 0})
            self.assertEqual(st_bad, 400)

            # Valid mix saved and exposed in /api/state
            st_ok, res_mix = _req("POST", "/api/mix", {"balance": 65, "news": 35, "photos": 0})
            self.assertEqual(st_ok, 200)
            self.assertEqual(res_mix["mix"], {"balance": 65, "news": 35, "photos": 0})

            # Seen + upvote recorded via POST /api/feed-vote
            st_seen, res_seen = _req("POST", "/api/feed-vote", {"item_id": "story-alpha", "kind": "news", "vote": "seen"})
            self.assertEqual(st_seen, 200)
            self.assertTrue(res_seen["seen"])

            st_up, res_up = _req("POST", "/api/feed-vote", {"item_id": "story-alpha", "kind": "news", "vote": "up"})
            self.assertEqual(st_up, 200)
            self.assertEqual(res_up["vote"], "up")

            # Unknown item_id and kind mismatch rejected
            st_unk, _ = _req("POST", "/api/feed-vote", {"item_id": "missing-id", "kind": "news", "vote": "up"})
            self.assertEqual(st_unk, 400)
            st_mm, _ = _req("POST", "/api/feed-vote", {"item_id": "story-alpha", "kind": "photo", "vote": "up"})
            self.assertEqual(st_mm, 400)

            # /api/state carries queue_zero_mix and enriched feed_items
            st_state, state = _req("GET", "/api/state")
            self.assertEqual(st_state, 200)
            self.assertEqual(state["queue_zero_mix"], {"balance": 65, "news": 35, "photos": 0})
            self.assertEqual(len(state["feed_items"]), 1)
            self.assertEqual(state["feed_items"][0]["id"], "story-alpha")
            self.assertTrue(state["feed_items"][0]["seen"])
            self.assertEqual(state["feed_items"][0]["vote"], "up")
            poll = f"/api/state?feed_rev={state['feed_rev']}"
            self.assertEqual(_req("GET", poll)[1]["feed_items"], {"unchanged": True, "rev": state["feed_rev"]})
            payload = {"item_id": "story-alpha", "kind": "news"}
            for bad in (
                {"vote": "dismiss"}, {"vote": ["down"]}, {"vote": "down", "reason": "unknown"},
                {"vote": "down", "quality_flag": True}, {"vote": "down", "note": "x" * 241},
                {"vote": "down", "quality_flag": "broken_text", "note": "Mixing feedback"},
                {"vote": "clear", "quality_flag": "broken_text"}, {"vote": "up", "reason": "topic"},
                {"vote": "down", "reason": "other"}, {"vote": "down", "reason": "hide", "mute_key": "override"},
            ):
                self.assertEqual(_req("POST", "/api/feed-vote", {**payload, **bad})[0], 400, bad)
            self.assertEqual(_req("POST", "/api/feed-vote", {**payload, "vote": "clear"})[0], 200)
            item = _req("GET", poll)[1]["feed_items"][0]
            self.assertIsNone(item["vote"])
            self.assertTrue(item["seen"])
            for detail in ({"reason": "topic"}, {"quality_flag": "broken_text"}, {"reason": "hide"}):
                status, result = _req("POST", "/api/feed-vote", {**payload, "vote": "down", **detail})
                self.assertEqual(status, 200)
            self.assertEqual(result["muted_item_ids"], ["story-alpha"])
            with contextlib.closing(sqlite3.connect(self.db_path)) as db:
                self.assertEqual(db.execute(
                    "SELECT note, reason, quality_flag, mute_key FROM feed_votes WHERE vote = 'down' ORDER BY id"
                ).fetchall(), [
                    ("", "topic", "", ""),
                    ("", "", "broken_text", ""),
                    ("", "hide", "", "publication:field notes"),
                ])
            self.assertEqual(_req("POST", "/api/feed-vote", {**payload, "vote": "clear"})[0], 200)
            self.assertIsNone(_req("GET", "/api/state")[1]["feed_items"][0]["vote"])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_poll_revisions_skip_large_sections_until_their_files_change(self) -> None:
        app = deck_pwa.DeckApp(self.db_path, token=self.token, dry_run_deliveries=True, now_fn=self.clock)
        self.addCleanup(app.close)
        app.balance_deck_file.parent.mkdir(exist_ok=True)

        def write_files(label):
            self._write_feed([{"id": f"story-{i}", "kind": "news", "title": label,
                               "url": f"https://example.org/{i}", "body_md": "word " * 500} for i in range(40)])
            app.balance_deck_file.write_text(json.dumps({
                "schema": "balance-deck.v1", "cards": [{"id": "quote-1", "text": label}],
            }))
            app.balance_deck_file.chmod(0o600)

        write_files("First")
        full = app.get_state()
        revs = {"feed_rev": full["feed_rev"], "deck_rev": full["balance_deck"]["rev"]}
        poll = app.get_state(**revs)
        self.assertEqual(poll["feed_items"], {"rev": revs["feed_rev"], "unchanged": True})
        self.assertEqual(poll["balance_deck"], {"rev": revs["deck_rev"], "unchanged": True})
        self.assertLess(len(json.dumps(poll)), len(json.dumps(full)) // 4)
        write_files("Other")
        updated = app.get_state(**revs)
        self.assertNotEqual(updated["feed_rev"], revs["feed_rev"])
        self.assertNotEqual(updated["balance_deck"]["rev"], revs["deck_rev"])
        self.assertEqual(updated["feed_items"][0]["title"], "Other")
        self.assertEqual(updated["balance_deck"]["cards"][0]["text"], "Other")

    def test_photo_votes_stay_out_of_reading_items_and_latest_photo_vote_wins(self) -> None:
        self._write_feed({"schema": "feed-items.v1", "items": [{
            "id": "story-alpha", "kind": "news", "title": "Main street rebuilt", "source": "Field Notes",
            "url": "https://example.org/main-street", "body_md": "Paragraph text.",
        }]})
        cfg = steer_config.load_steer_config(use_starter_only=True)
        app = deck_pwa.DeckApp(db_path=self.db_path, token=self.token, config=cfg, dry_run_deliveries=True, now_fn=self.clock)
        try:
            photo, _ = mix_photos.store_photo(self.root, mix_photos.make_demo_photo_bytes(), now_dt=self.clock())
            pid = photo["id"]
            # A reading item is never a photo, and a photo vote never needs feed_items.json.
            with self.assertRaisesRegex(ValueError, "unknown item_id"):
                app.feed_vote({"item_id": "story-alpha", "kind": "photo", "vote": "down"})
            app.feed_vote({"item_id": pid, "kind": "photo", "vote": "down"})
            app.feed_vote({"item_id": "story-alpha", "kind": "news", "vote": "up"})
            state = app.get_state()
            self.assertEqual([(p["id"], p["hidden"]) for p in state["mix_photos"]], [(pid, True)])
            self.assertEqual([(it["id"], it["vote"]) for it in state["feed_items"]], [("story-alpha", "up")])
            app.feed_vote({"item_id": pid, "kind": "photo", "vote": "clear"})
            app.feed_vote({"item_id": pid, "kind": "photo", "vote": "down"})
            app.feed_vote({"item_id": pid, "kind": "photo", "vote": "clear"})
            self.assertFalse(app.get_state()["mix_photos"][0]["hidden"])
        finally:
            app.close()

    def test_legacy_feed_votes_keep_history_through_clear_migration(self) -> None:
        with contextlib.closing(sqlite3.connect(self.db_path)) as db, db:
            db.execute("DROP TABLE IF EXISTS feed_votes")
            db.execute("""
                CREATE TABLE feed_votes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, item_id TEXT NOT NULL,
                    kind TEXT NOT NULL CHECK(kind IN ('news', 'photo')),
                    vote TEXT NOT NULL CHECK(vote IN ('up', 'down', 'seen')),
                    note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
                )
            """)
            db.execute("INSERT INTO feed_votes VALUES (42, 'story-alpha', 'news', 'up', '', '2026-12-09')")
        daemon = desk_d.DeskDaemon(db_path=self.db_path)
        try:
            self.assertEqual(daemon.feed_vote_summary()["story-alpha"]["vote"], "up")
            self.assertGreater(daemon.record_feed_vote(item_id="story-alpha", kind="news", vote="clear"), 42)
            daemon.record_feed_vote(item_id="story-alpha", kind="news", vote="seen")
            self.assertIsNone(daemon.feed_vote_summary()["story-alpha"]["vote"])
        finally:
            daemon.close()

    def test_demo_mode_seeds_news_items_and_70_30_mix(self) -> None:
        demo_mode.seed_demo_workspace(self.db_path, self.root / "assets", self.root / "balance-deck" / "deck.json")
        cfg = steer_config.load_steer_config(use_starter_only=True)
        app = deck_pwa.DeckApp(db_path=self.db_path, demo_mode=True, config=cfg, now_fn=self.clock)
        state = app.get_state()
        self.assertEqual(state["queue_zero_mix"], {"balance": 70, "news": 30, "photos": 0})
        self.assertEqual(len(state["feed_items"]), 2)
        self.assertTrue(all(it["kind"] == "news" and it["body_md"] for it in state["feed_items"]))
        self.assertTrue(all(it["seen"] is False and it["vote"] is None for it in state["feed_items"]))


if __name__ == "__main__":
    unittest.main()
