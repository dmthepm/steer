#!/usr/bin/env python3
"""The read paths a phone polls stay on their indexes, and the faster queries answer exactly what the plain ones do.

Plans, statement counts and rows are checked, never wall-clock time, so a busy machine cannot fail this file."""

from __future__ import annotations

import datetime as dt
import random
import re
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_pwa  # noqa: E402
import deck_views  # noqa: E402
import desk_d  # noqa: E402
import steer_config  # noqa: E402

NOW = dt.datetime(2026, 12, 9, 20, 0, tzinfo=dt.timezone.utc)
TOKEN = "tok-read-path-0123456789abcdef"
NEW_INDEXES = {"idx_items_archived_at", "idx_items_status_resolved"}


def ago(**kw) -> str:
    return desk_d.iso_utc(NOW - dt.timedelta(**kw))


class Recorder(sqlite3.Connection):
    """A connection that keeps every statement it runs, with its parameters."""

    def execute(self, sql, params=()):  # type: ignore[override]
        self.__dict__.setdefault("ran", []).append((sql, params))
        return super().execute(sql, params)


class ReadPathCase(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.db = Path(td.name) / "desk.db"
        self.d = desk_d.DeskDaemon(self.db, now_fn=lambda: NOW)
        self.addCleanup(self.d.close)

    def add(self, code, *, owner="ops", kind="question", status="delivered", created=None, resolved=None, parent=None, folded=None):
        created = created or ago(days=2)
        with self.d.conn:
            self.d.conn.execute(
                "INSERT INTO items(code, kind, owner, target_agent, urgency, status, subject, body, created_at, resolved_at, "
                "parent_code, folded_into) VALUES (?, ?, ?, 'agent', 'normal', ?, ?, 'Body', ?, ?, ?, ?)",
                (code, kind, owner, status, f"Subject {code}", created, None if status == "open" else (resolved or created), parent, folded))

    def fill(self, seed=7, n=160):
        """A mixed ledger: two workspaces, threads, folds, mixed-case links, same-second turns and missing resolved_at."""
        rnd = random.Random(seed)
        codes = {"ops": [], "product": []}
        for i in range(1, n + 1):
            owner = rnd.choice(["ops", "product"])
            mine = codes[owner]
            link = lambda p: (rnd.choice(mine) if rnd.random() < 0.8 else rnd.choice(mine).lower()) if mine and rnd.random() < p else None
            at = ago(hours=rnd.choice([1, 2, 30, 100, 300, 300, 900]))
            self.add(f"{'O' if owner == 'ops' else 'P'}{i}", owner=owner, kind=rnd.choice(["question", "dump", "notice", "action"]),
                     status=rnd.choice(["open", "answered", "delivered", "delivered", "held", "expired"]),
                     created=at, parent=link(0.6), folded=link(0.15))
            mine.append(f"{'O' if owner == 'ops' else 'P'}{i}")
        with self.d.conn:
            self.d.conn.execute("UPDATE items SET resolved_at = NULL WHERE id % 11 = 0")

    def record(self, fn):
        """(result, [(sql, params)]) of fn(daemon) on a recording read connection."""
        conn = sqlite3.connect(self.db, factory=Recorder)
        self.addCleanup(conn.close)
        conn.row_factory = sqlite3.Row
        d = desk_d.DeskDaemon(self.db, now_fn=lambda: NOW, conn=conn)
        conn.__dict__["ran"] = []
        out = fn(d)
        return out, list(conn.__dict__["ran"])

    def plan(self, sql, params):
        self.d.conn.create_aggregate("steer_history_gen", 4, deck_views._HistoryGen)
        return [r[3] for r in self.d.conn.execute("EXPLAIN QUERY PLAN " + sql, params).fetchall()]


class IndexTests(ReadPathCase):
    def test_a_card_table_older_than_resolved_at_still_opens(self) -> None:
        old = Path(self.db).with_name("old.db")
        conn = sqlite3.connect(old)
        conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT UNIQUE NOT NULL, kind TEXT NOT NULL "
                     "CHECK(kind IN ('question', 'approval', 'dump', 'notice', 'action')), owner TEXT NOT NULL, target_agent TEXT NOT NULL, "
                     "urgency TEXT NOT NULL, status TEXT NOT NULL, subject TEXT NOT NULL DEFAULT '', body TEXT NOT NULL, media_path TEXT, "
                     "outbound_guid TEXT, created_at TEXT NOT NULL)")
        conn.execute("INSERT INTO items(code, kind, owner, target_agent, urgency, status, body, created_at) "
                     "VALUES ('A1', 'question', 'ops', 'a', 'normal', 'delivered', 'b', ?)", (ago(hours=1),))
        conn.commit()
        conn.close()
        d = desk_d.DeskDaemon(old, now_fn=lambda: NOW)
        self.addCleanup(d.close)
        self.assertEqual(deck_views.recent_stats(d, tz_name="UTC")["cleared_today"], 1)

    def test_an_existing_database_gains_the_indexes_on_its_next_open(self) -> None:
        for name in NEW_INDEXES:
            self.d.conn.execute(f"DROP INDEX {name}")
        self.d.conn.commit()
        again = desk_d.DeskDaemon(self.db, now_fn=lambda: NOW)
        self.addCleanup(again.close)
        have = {r[0] for r in again.conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
        self.assertLessEqual(NEW_INDEXES, have)

    def test_thread_children_are_two_index_searches_never_a_workspace_read(self) -> None:
        self.add("A1")
        self.add("A2", parent="A1")
        _, ran = self.record(lambda d: deck_views.attach_thread(d, {"id": 1, "code": "A1", "owner": "ops"}))
        children = [(s, p) for s, p in ran if "id NOT IN (" in s]
        self.assertEqual(len(children), 2)  # one per card in the thread
        plan = self.plan(*children[0])
        self.assertTrue(any("idx_items_thread_children (owner=? AND <expr>=?)" in x for x in plan), plan)
        self.assertTrue(any("idx_items_owner_folded_into (owner=? AND <expr>=?)" in x for x in plan), plan)
        self.assertFalse([x for x in plan if x.startswith("SCAN items") or x.endswith("(owner=?)")], plan)

    def test_todays_counts_never_read_the_whole_ledger(self) -> None:
        self.fill()
        _, ran = self.record(lambda d: deck_views.recent_stats(d, tz_name="UTC"))
        self.assertEqual(len(ran), 3)
        for sql, params in ran:
            on_items = [x for x in self.plan(sql, params) if re.match(r"(SCAN|SEARCH) items\b", x) and "PRIMARY KEY" not in x]
            self.assertTrue(on_items)
            for step in on_items:
                self.assertIn("INDEX", step)
                if "COALESCE(resolved_at, created_at) >= ?" in sql:
                    self.assertIn("SEARCH items USING", step)
                    self.assertIn("idx_items_archived_at (<expr>>?)", step)

    def test_the_working_list_reads_only_its_window(self) -> None:
        _, ran = self.record(lambda d: deck_views.load_waiting_items(d.conn, cutoff=ago(hours=6), working_starts_provider=None))
        plan = self.plan(*ran[0])
        self.assertIn("SEARCH i USING INDEX idx_items_status_resolved (status=? AND resolved_at>?)", plan)

    def test_closes_are_read_from_their_keys_not_from_every_card(self) -> None:
        _, ran = self.record(lambda d: deck_views.load_owed(d.conn, now_dt=NOW))
        closes = [(s, p) for s, p in ran if "CROSS JOIN items i" in s]
        self.assertEqual(len(closes), 2)
        for sql, params in closes:
            plan = self.plan(sql, params)
            self.assertFalse([x for x in plan if x.startswith("SCAN")], plan)
            self.assertTrue(any("(key>? AND key<?)" in x for x in plan), plan)
            self.assertIn("SEARCH i USING INDEX idx_items_code_upper (<expr>=?)", plan)
            self.assertFalse([x for x in plan if x.endswith("(owner=?)")], plan)


class SameAnswerTests(ReadPathCase):
    def test_children_match_the_plain_or_for_folds_case_and_workspace(self) -> None:
        self.fill()
        # The same code text in two workspaces, a card that is both child and fold, and a lower-case link.
        self.add("Z1")
        self.add("Z2", parent="z1", folded="Z1")
        self.add("Z3", folded="z1")
        self.add("Z4", owner="product", parent="Z1")
        rows = [dict(r) for r in self.d.conn.execute("SELECT * FROM items").fetchall()]
        cards = {r["code"]: r for r in rows}

        def plain(card):
            """The walk written out in Python: up to 12 ancestors, then children newest first, 25 cards at most."""
            up = lambda s: str(s or "").upper()
            mine = [r for r in rows if r["owner"] == card["owner"]]
            got = [card]
            for _ in range(12):
                link = got[-1]["parent_code"] or got[-1]["folded_into"]
                parent = next((r for r in mine if link and up(r["code"]) == up(link)), None)
                if parent is None or parent in got:
                    break
                got.append(parent)
            for node in got:
                kids = [r for r in mine if up(node["code"]) in (up(r["parent_code"]), up(r["folded_into"])) and r not in got]
                kids.sort(key=lambda r: (r["created_at"], r["id"]), reverse=True)
                got.extend(kids[:25 - len(got)])
            return [r["code"] for r in sorted(got, key=lambda r: (r["created_at"], r["id"]))] if len(got) > 1 else []

        for code, card in cards.items():
            thread = deck_views.attach_thread(self.d, dict(card))["thread"]
            self.assertEqual([t["code"] for t in thread], plain(card), code)
        self.assertEqual({t["code"] for t in deck_views.attach_thread(self.d, dict(cards["Z1"]))["thread"]}, {"Z1", "Z2", "Z3"})

    def test_closed_in_a_day_matches_the_shared_code_rule(self) -> None:
        for n in range(1, 8):
            self.add(f"A{n}", resolved=ago(hours=30))
        self.add("a3", owner="product", resolved=ago(hours=30))  # A3 now names two cards, so its keys name neither
        ack = lambda **kw: '{"status":"Shipped","done":true,"closed_at":"%s"}' % ago(**kw)
        meta = {"waiting_ack:A1": ack(hours=2), "waiting_ack:A2": ack(hours=40), "waiting_ack:A3": ack(hours=2),
                "waiting_ack:a4": ack(hours=2), "waiting_ack:A5": "not json", "waiting_ack:A99": ack(hours=1),
                "waiting_closed_by:A6": "a1", "waiting_closed_by:A3": "A1", "waiting_closed_by:A7": "A1"}
        at = desk_d.WAITING_CLOSED_AT_META_PREFIX
        meta |= {f"{at}A6": ago(hours=1), f"{at}A3": ago(hours=1), f"{at}A7": ago(hours=50)}
        with self.d.conn:
            self.d.conn.executemany("INSERT INTO meta(key, value) VALUES (?, ?)", meta.items())
        closed = lambda **kw: [(c["code"], c["how"], c.get("by")) for c in deck_views.load_owed(self.d.conn, now_dt=NOW, **kw)["closed_24h"]]
        self.assertEqual(closed(), [("A6", "card", "A1"), ("A1", "done", None)])
        self.assertEqual(closed(owner="product"), [])

    def test_todays_counts_match_a_plain_count(self) -> None:
        empty = deck_views.recent_stats(self.d, tz_name="UTC")
        self.assertEqual(empty, dict.fromkeys(("total_recent", "cleared_today", "decisions_today", "dumps_today", "threads_today"), 0))
        self.fill()
        start = deck_views.local_today_start_iso(NOW, tz_name="UTC")
        rows = [r for r in self.d.conn.execute("SELECT * FROM items").fetchall() if r["status"] != "open"]
        today = [r for r in rows if (r["resolved_at"] or r["created_at"]) >= start]
        got = deck_views.recent_stats(self.d, tz_name="UTC")
        self.assertEqual((got["total_recent"], got["cleared_today"]), (len(rows), len(today)))
        self.assertEqual(got["dumps_today"], sum(r["kind"] == "dump" for r in today))
        self.assertEqual(got["decisions_today"], sum(r["kind"] != "dump" for r in today))
        self.assertGreater(got["cleared_today"], 0)
        page = deck_views.query_recent_activity(self.d, group="thread", window="today", tz_name="UTC")
        self.assertEqual(got["threads_today"], page["total"])

    def test_history_rolls_the_range_up_once_and_pages_every_thread_exactly_once(self) -> None:
        self.fill()
        ask = lambda **kw: deck_views.query_recent_activity(self.d, group="thread", window="all", tz_name="UTC", **kw)
        _, ran = self.record(lambda d: deck_views.query_recent_activity(d, group="thread", window="all", tz_name="UTC"))
        rollups = [s for s, _ in ran if "WITH RECURSIVE" in s]
        self.assertEqual(len(rollups), 2)  # the range asked for, and today's tab count
        full = ask(limit=50)
        self.assertEqual(sum(full["counts"].values()), full["total"])
        for owner, n in full["counts"].items():
            page = ask(owner=owner, limit=7)
            seen = [r["root_code"] for r in page["items"]]
            while page["more"]:
                left = page["more"][owner]
                self.assertEqual(left["left"], n - len(seen))
                page = ask(owner=owner, limit=7, before=left["before"])
                self.assertNotIn("stale", page)
                seen += [r["root_code"] for r in page["items"]]
            self.assertEqual((len(seen), len(set(seen))), (n, n))

    def test_a_cursor_from_an_older_ledger_is_still_refused(self) -> None:
        self.fill()
        ask = lambda **kw: deck_views.query_recent_activity(self.d, group="thread", owner="ops", window="all", tz_name="UTC", limit=5, **kw)
        before = ask()["more"]["ops"]["before"]
        self.add("O900", resolved=ago(minutes=1))
        late = ask(before=before)
        self.assertEqual((late["items"], late["more"], late["stale"]), ([], {}, True))


class FreshAnswerTests(ReadPathCase):
    def test_the_next_poll_shows_a_write_at_once(self) -> None:
        """Nothing here is cached: a card, its follow-up and a close all show on the very next read."""
        self.add("A1", status="open", created=ago(minutes=9))
        app = deck_pwa.DeckApp(self.db, token=TOKEN, dry_run_deliveries=True, now_fn=lambda: NOW,
                               config=steer_config.load_steer_config(use_starter_only=True))
        self.addCleanup(app.close)
        first = app.get_state(with_feed=False)
        self.assertEqual(([i["code"] for i in first["items"]], first["items"][0]["thread"]), (["A1"], []))
        cleared = first["recent_stats"]["cleared_today"]
        self.add("A2", status="open", created=ago(minutes=5), parent="A1")
        second = app.get_state(with_feed=False)
        self.assertEqual([[t["code"] for t in i["thread"]] for i in second["items"]], [["A1", "A2"]] * 2)
        with self.d.conn:
            self.d.conn.execute("UPDATE items SET status = 'answered', resolved_at = ? WHERE code = 'A2'", (ago(minutes=1),))
        third = app.get_state(with_feed=False)
        self.assertEqual([i["code"] for i in third["items"]], ["A1"])
        self.assertEqual(third["recent_stats"]["cleared_today"], cleared + 1)


if __name__ == "__main__":
    unittest.main()
