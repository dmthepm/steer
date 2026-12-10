#!/usr/bin/env python3
"""HS432: /api/recent Workspace ledger — group=thread rollup, window=, q= search, and the derived outcome."""

from __future__ import annotations

import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_views  # noqa: E402
import desk_d  # noqa: E402

# Wednesday 9 Dec 2026, 20:00 UTC (noon in Los Angeles; the tests pin tz_name="UTC" for exact day edges).
NOW = dt.datetime(2026, 12, 9, 20, 0, tzinfo=dt.timezone.utc)


def ago(**kw) -> str:
    return desk_d.iso_utc(NOW - dt.timedelta(**kw))


class LedgerFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory()
        self.d = desk_d.DeskDaemon(Path(self.td.name) / "desk.db", now_fn=lambda: NOW)

    def tearDown(self) -> None:
        self.d.close()
        self.td.cleanup()

    def card(self, owner="product", subject="Ship?", body="b", *, reply=None, at=None, kind="question",
             parent=None, options=None, status="delivered", folded=None):
        it = self.d.create_item(owner=owner, target_agent=f"{owner}-orchestrator", kind=kind, subject=subject,
                                body=body, parent_code=parent, options=options)
        when = at or ago(minutes=5)
        self.d.conn.execute(
            "UPDATE items SET status = ?, reply_text = ?, created_at = ?, resolved_at = ?, folded_into = ? WHERE code = ?",
            (status, reply, when, when, folded, it["code"]),
        )
        self.d.conn.commit()
        return it["code"]

    def ack(self, code, status_text):
        payload = {"status": status_text, "at": ago(minutes=1), "history": [{"status": status_text, "at": ago(minutes=1)}]}
        self.d.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (f"waiting_ack:{code}", json.dumps(payload)))
        self.d.conn.commit()

    def threads(self, **kw):
        kw.setdefault("tz_name", "UTC")
        return deck_views.query_recent_activity(self.d, group="thread", **kw)


class ThreadRollupTests(LedgerFixture):
    def test_turns_roll_up_to_the_root_with_newest_turn_time_and_outcome(self) -> None:
        root = self.card(subject="Disk at 86%", reply="steer: what is using it?", at=ago(minutes=50))
        mid = self.card(subject="Disk: stale images", reply="A: Prune them", at=ago(minutes=30), parent=root,
                        options=[{"key": "A", "label": "Prune them"}])
        last = self.card(subject="Prune routine live", reply="Acknowledged", kind="notice", at=ago(minutes=3), parent=mid)
        self.ack(last, "Pruned 41 GB")
        solo = self.card(owner="ops", subject="Rotate key", reply="Yes", at=ago(minutes=10))
        out = self.threads(window="today")
        self.assertEqual(out["group"], "thread")
        self.assertEqual(out["total"], 2)
        first = out["items"][0]
        self.assertEqual((first["code"], first["root_code"], first["last_code"]), (root, root, last))
        self.assertEqual(first["turns"], 3)
        self.assertEqual(first["last_at"], ago(minutes=3))
        self.assertEqual(first["root_subject"], "Disk at 86%")
        self.assertEqual(first["title"], "Prune routine live")
        self.assertEqual(first["outcome"], {"type": "read", "text": "Pruned 41 GB"})
        self.assertEqual(out["items"][1]["code"], solo)
        self.assertEqual(out["items"][1]["outcome"], {"type": "chose", "text": "Approved"})

    def test_thread_pages_by_root_not_by_row(self) -> None:
        for i in range(5):
            r = self.card(subject=f"T{i}", reply="Done", at=ago(minutes=60 - i))
            self.card(subject=f"T{i} b", reply="Done", at=ago(minutes=40 - i), parent=r)
        p1 = self.threads(limit=2, window="all")
        p3 = self.threads(limit=2, offset=4, window="all")
        self.assertEqual((p1["total"], len(p1["items"]), p1["has_more"]), (5, 2, True))
        self.assertEqual((len(p3["items"]), p3["has_more"]), (1, False))
        self.assertTrue(all(it["turns"] == 2 for it in p1["items"]))

    def test_parent_cycles_and_cross_owner_parents_are_bounded(self) -> None:
        a = self.card(subject="A", reply="Done")
        b = self.card(subject="B", reply="Done", parent=a)
        self.d.conn.execute("UPDATE items SET parent_code = ? WHERE code = ?", (b, a))
        self.d.conn.commit()
        other = self.card(owner="ops", subject="ops child", reply="Done")
        self.d.conn.execute("UPDATE items SET parent_code = ? WHERE code = ?", (a, other))
        self.d.conn.commit()
        out = self.threads(window="all")
        self.assertLessEqual(len(out["items"]), 3)
        self.assertIn(other, {it["code"] for it in out["items"]}, "a parent in another workspace is not this thread")

    def test_windows_use_local_day_boundaries(self) -> None:
        today = self.card(subject="today", reply="Done", at=ago(hours=1))
        week = self.card(subject="three days", reply="Done", at=ago(days=3))
        old = self.card(subject="ten days", reply="Done", at=ago(days=10))
        codes = lambda w: {it["code"] for it in self.threads(window=w)["items"]}  # noqa: E731
        self.assertEqual(codes("today"), {today})
        self.assertEqual(codes("week"), {today, week})
        self.assertEqual(codes("earlier"), {old})
        self.assertEqual(codes("all"), {today, week, old})
        self.assertEqual(deck_views.local_day_start_iso(NOW, tz_name="UTC"), "2026-12-09T00:00:00Z")
        self.assertEqual(deck_views.local_day_start_iso(NOW, days_back=6, tz_name="UTC"), "2026-12-03T00:00:00Z")
        # Los Angeles: midnight local is 08:00Z (PST).
        self.assertEqual(deck_views.local_day_start_iso(NOW, tz_name="America/Los_Angeles"), "2026-12-09T08:00:00Z")

    def test_owner_and_window_and_q_combine(self) -> None:
        self.card(owner="product", subject="Pricing headline", reply="Done", at=ago(hours=1))
        ops = self.card(owner="ops", subject="Pricing alarm", reply="Done", at=ago(hours=1))
        self.card(owner="ops", subject="Pricing old", reply="Done", at=ago(days=9))
        out = self.threads(owner="ops", window="today", q="pricing")
        self.assertEqual([it["code"] for it in out["items"]], [ops])
        self.assertEqual(out["q"], "pricing")


    def test_latest_turn_is_ranked_by_time_then_id_as_one_row(self) -> None:
        root = self.card(subject="Root", reply="steer: go", at=ago(minutes=60))
        late = self.card(subject="Late answer", reply="A: Keep it", at=ago(minutes=2), parent=root)
        self.card(subject="Early answer", reply="B: Drop it", at=ago(minutes=20), parent=root)  # higher id, older
        item = self.threads(window="all")["items"][0]
        self.assertEqual((item["last_code"], item["turns"], item["last_at"]), (late, 3, ago(minutes=2)))
        self.assertEqual((item["outcome"]["type"], item["outcome"]["text"]), ("chose", "Keep it"))
        self.assertEqual(item["title"], "Late answer")

    def test_threads_page_in_sql_not_python(self) -> None:
        for i in range(15):
            self.card(subject=f"T{i}", reply="Done", at=ago(minutes=100 - i))
        seen = []
        real = self.d.conn

        class Spy:
            def __getattr__(self, name):
                return getattr(real, name)

            def execute(self, sql, *a):
                cur = real.execute(sql, *a)
                if "LIMIT ? OFFSET ?" in sql:
                    rows = cur.fetchall()
                    seen.append((sql, len(rows)))
                    return _Rows(rows)
                return cur

        class _Rows:
            def __init__(self, rows):
                self.rows = rows

            def fetchall(self):
                return self.rows

        self.d.conn = Spy()
        try:
            out = self.threads(limit=2, offset=4, window="all")
        finally:
            self.d.conn = real
        self.assertEqual((out["total"], len(out["items"]), out["has_more"]), (15, 2, True))
        self.assertEqual([it["subject"] for it in out["items"]], ["T10", "T9"])
        self.assertEqual(len(seen), 1)
        self.assertIn("ROW_NUMBER()", seen[0][0])
        self.assertEqual(seen[0][1], 2, "only the requested page of threads leaves SQLite")

    def test_same_code_in_two_owners_never_crosses_workspaces(self) -> None:
        p_root = self.card(owner="product", subject="Product root", reply="steer: go", at=ago(minutes=50))
        p_kid = self.card(owner="product", subject="Product turn", reply="Done", at=ago(minutes=5), parent=p_root)
        o_root = self.card(owner="ops", subject="Ops root", reply="steer: go", at=ago(minutes=40))
        o_kid = self.card(owner="ops", subject="Ops turn", reply="steer: wait", at=ago(minutes=4), parent=o_root)
        o_fold = self.card(owner="ops", subject="Ops fold target", reply="Done", at=ago(minutes=90))
        # Legacy import: the ops root and fold target reuse product codes (codes are matched case-insensitively).
        self.d.conn.execute("UPDATE items SET code = ? WHERE code = ?", (p_root.lower(), o_root))
        self.d.conn.execute("UPDATE items SET parent_code = ? WHERE code = ?", (p_root.lower(), o_kid))
        self.d.conn.execute("UPDATE items SET code = ? WHERE code = ?", (p_kid.lower(), o_fold))
        self.d.conn.execute("UPDATE items SET folded_into = ? WHERE code = ?", (p_kid.lower(), o_kid))
        self.d.conn.commit()
        items = {it["owner"]: it for it in self.threads(window="all")["items"] if it["code"] == p_root}
        self.assertEqual(items["product"]["root_subject"], "Product root")
        self.assertEqual(items["ops"]["root_subject"], "Ops root")
        self.assertEqual(items["ops"]["root_kind"], "question")
        self.assertEqual(items["ops"]["outcome"], {"type": "folded", "text": "Ops fold target"})
        self.assertEqual(items["ops"]["turns"], 2)
        followed = deck_views.load_followed_codes(self.d.conn, [{"owner": "product", "code": p_root},
                                                                {"owner": "ops", "code": p_kid}])
        self.assertEqual(followed, {("product", p_root)}, "an ops child of a product-coded root is not a product follow-up")


class WorkspaceCountTests(LedgerFixture):
    """D422: every History number counts threads in the selected range, never the rows on the loaded page."""

    def setUp(self) -> None:
        super().setUp()
        # ops: 3 threads today (one of them 3 turns), 2 more earlier this week, 1 older.
        root = self.card(owner="ops", subject="Disk", reply="steer: why?", at=ago(hours=3))
        mid = self.card(owner="ops", subject="Disk b", reply="A: Prune", at=ago(hours=2), parent=root)
        self.card(owner="ops", subject="Disk c", reply="Done", at=ago(hours=1), parent=mid)
        self.card(owner="ops", subject="Keys", reply="Done", at=ago(minutes=20))
        self.card(owner="ops", subject="Backups", reply="Done", at=ago(minutes=10))
        self.card(owner="ops", subject="Tuesday", reply="Done", at=ago(days=2))
        self.card(owner="ops", subject="Monday", reply="Done", at=ago(days=3))
        self.card(owner="ops", subject="Ancient", reply="Done", at=ago(days=20))
        # product: 1 thread today, 1 this week. personal: this week only. An open card is never history.
        self.card(owner="product", subject="Pricing", reply="Done", at=ago(minutes=30))
        self.card(owner="product", subject="Pricing last week", reply="Done", at=ago(days=4))
        self.card(owner="personal", subject="Dentist", reply="Done", at=ago(days=5))
        self.card(owner="ops", subject="Still open", status="open", at=ago(minutes=1))

    def test_counts_follow_the_range(self) -> None:
        counts = lambda w: self.threads(window=w)["counts"]  # noqa: E731
        self.assertEqual(counts("today"), {"ops": 3, "product": 1})
        self.assertEqual(counts("week"), {"ops": 5, "product": 2, "personal": 1})
        self.assertEqual(counts("earlier"), {"ops": 1})
        self.assertEqual(counts("all"), {"ops": 6, "product": 2, "personal": 1})

    def test_counts_do_not_depend_on_the_page(self) -> None:
        # The reported bug: page 1 of Today and of This week are the same newest rows, so a count of rows cannot differ.
        today, week = self.threads(window="today", limit=2), self.threads(window="week", limit=2)
        self.assertEqual([it["code"] for it in today["items"]], [it["code"] for it in week["items"]])
        self.assertNotEqual(today["counts"], week["counts"])
        for win, want in (("today", {"ops": 3, "product": 1}), ("week", {"ops": 5, "product": 2, "personal": 1})):
            for lim, off in ((1, 0), (2, 2), (50, 0), (5, 500)):
                out = self.threads(window=win, limit=lim, offset=off)
                self.assertEqual(out["counts"], want, (win, lim, off))
                self.assertEqual(out["total"], sum(want.values()))

    def test_one_workspace_pages_on_its_own_from_the_rows_already_shown(self) -> None:
        first = self.threads(window="week", limit=3)
        shown = [it["code"] for it in first["items"] if it["owner"] == "ops"]
        rest = self.threads(window="week", owner="ops", offset=len(shown), limit=50)
        self.assertEqual(rest["counts"], {"ops": 5})
        self.assertEqual(len(shown) + len(rest["items"]), 5)
        self.assertFalse(set(shown) & {it["code"] for it in rest["items"]})
        self.assertFalse(rest["has_more"])

    def test_search_counts_matching_threads_per_workspace(self) -> None:
        out = self.threads(window="all", q="pricing")
        self.assertEqual((out["counts"], out["total"]), ({"product": 2}, 2))
        self.assertEqual(self.threads(window="all", q="prune")["counts"], {"ops": 1}, "matched by any turn, counted once")
        self.assertEqual(self.threads(window="all", q="zebra")["counts"], {})

    def test_tab_count_is_threads_today_and_equals_the_today_list(self) -> None:
        stats = deck_views.recent_stats(self.d, tz_name="UTC")
        today = self.threads(window="today")
        self.assertEqual(stats["threads_today"], 4)
        self.assertEqual(stats["threads_today"], today["total"])
        self.assertEqual(stats["threads_today"], sum(today["counts"].values()))
        self.assertEqual(stats["cleared_today"], 6, "cards cleared today stays a card count (a 3-turn thread is 3 cards)")
        self.assertEqual(today["stats"], stats)

    def test_flat_feed_has_no_counts(self) -> None:
        self.assertNotIn("counts", deck_views.query_recent_activity(self.d, tz_name="UTC"))


class RoundTwoTests(LedgerFixture):
    """D422 round 2: the server owns every History number and every page position."""

    def setUp(self) -> None:
        super().setUp()
        # ops: 7 threads, product: 3, all inside today, newest first by minute.
        self.ops = [self.card(owner="ops", subject=f"ops {i}", reply="Done", at=ago(minutes=10 + i)) for i in range(7)]
        self.product = [self.card(owner="product", subject=f"product {i}", reply="Done", at=ago(minutes=5 + 20 * i)) for i in range(3)]

    def page_all(self, owner, first, **kw):
        """Every later page of one card, following the server's cursor until it says nothing is left."""
        codes, more = [], first["more"].get(owner)
        while more:
            page = self.threads(owner=owner, before=more["before"], **kw)
            self.assertTrue(all(it["owner"] == owner for it in page["items"]))
            self.assertEqual(set(page["more"]) - {owner}, set(), "a card's page speaks for that card only")
            codes += [it["code"] for it in page["items"]]
            more = page["more"].get(owner)
        return codes

    def test_more_is_what_lies_past_the_page_per_workspace(self) -> None:
        first = self.threads(window="today", limit=4)
        self.assertEqual(first["counts"], {"ops": 7, "product": 3})
        shown = {own: sum(1 for it in first["items"] if it["owner"] == own) for own in ("ops", "product")}
        self.assertEqual(shown, {"ops": 3, "product": 1})
        self.assertEqual({own: m["left"] for own, m in first["more"].items()}, {"ops": 4, "product": 2})
        for own in ("ops", "product"):
            self.assertEqual(shown[own] + first["more"][own]["left"], first["counts"][own], "rows + left = the range total")
        self.assertTrue(first["has_more"])
        whole = self.threads(window="today", limit=50)
        self.assertEqual((whole["more"], whole["has_more"]), ({}, False), "everything on screen: nothing to load")
        self.assertEqual(self.threads(window="today", q="zebra")["more"], {})

    def test_a_card_pages_by_cursor_to_exactly_its_range_total(self) -> None:
        first = self.threads(window="today", limit=4)
        for own, codes in (("ops", self.ops), ("product", self.product)):
            shown = [it["code"] for it in first["items"] if it["owner"] == own]
            rest = self.page_all(own, first, window="today", limit=2)
            self.assertEqual(shown + rest, codes, f"{own}: every thread once, newest first")
        step = self.threads(window="today", owner="ops", before=first["more"]["ops"]["before"], limit=2)
        self.assertEqual((len(step["items"]), step["counts"], step["more"]["ops"]["left"], step["total"]), (2, {"ops": 7}, 2, 7))

    def test_threads_that_arrive_between_pages_never_shift_or_undercount(self) -> None:
        # Finding 2: with offsets, two new ops threads push page 2 back onto rows already shown, so the card ends
        # two rows short of its total. A cursor is a position: later pages are exactly the older rows.
        first = self.threads(window="today", limit=4)
        shown = [it["code"] for it in first["items"] if it["owner"] == "ops"]
        fresh = [self.card(owner="ops", subject=f"new {i}", reply="Done", at=ago(minutes=1 + i)) for i in range(2)]
        rest = self.page_all("ops", first, window="today", limit=2)
        self.assertEqual(shown + rest, self.ops, "no row repeated, none skipped")
        self.assertFalse(set(fresh) & set(rest))
        last = self.threads(window="today", owner="ops", before=first["more"]["ops"]["before"], limit=50)
        self.assertEqual(last["counts"], {"ops": 9}, "the total stays the server's: it now includes the two arrivals")
        self.assertEqual((last["more"], last["has_more"]), ({}, False), "and nothing is left that cannot load")
        self.assertEqual(len(shown) + len(last["items"]), 7)

    def test_same_code_in_two_workspaces_counts_and_pages_as_two_threads(self) -> None:
        # Finding 1: a legacy import reuses a product code in ops (codes match case-insensitively). Each workspace
        # keeps its own row and its own 1.
        self.d.conn.execute("UPDATE items SET created_at = ?, resolved_at = ? WHERE status != 'open'", (ago(days=30), ago(days=30)))
        self.d.conn.commit()
        p = self.card(owner="product", subject="Product twin", reply="Done", at=ago(minutes=9))
        o = self.card(owner="ops", subject="Ops twin", reply="Done", at=ago(minutes=3))
        self.d.conn.execute("UPDATE items SET code = ? WHERE code = ?", (p.lower(), o))
        self.d.conn.commit()
        first = self.threads(window="today", limit=1)
        self.assertEqual([(it["owner"], it["root_code"]) for it in first["items"]], [("ops", p)])
        self.assertEqual(first["counts"], {"ops": 1, "product": 1})
        self.assertEqual(first["more"]["product"]["left"], 1)
        rest = self.threads(window="today", owner="product", before=first["more"]["product"]["before"])
        self.assertEqual([(it["owner"], it["root_code"], it["title"]) for it in rest["items"]], [("product", p, "Product twin")])
        self.assertEqual((rest["counts"], rest["more"]), ({"product": 1}, {}))

    def test_a_retired_workspace_still_pages_by_its_archived_owner(self) -> None:
        # Finding 3: counts list every archived owner, so the card's own page must accept that same identity.
        for code in self.product:
            self.d.conn.execute("UPDATE items SET owner = 'all' WHERE code = ?", (code,))
        self.d.conn.execute("UPDATE items SET owner = 'retired-2024' WHERE code = ?", (self.ops[6],))
        self.d.conn.commit()
        self.assertNotIn("all", desk_d.OWNERS)
        first = self.threads(window="today", limit=2)
        self.assertEqual(first["counts"], {"ops": 6, "all": 3, "retired-2024": 1})
        self.assertEqual(self.page_all("all", first, window="today", limit=2), self.product[1:])
        self.assertEqual(self.page_all("retired-2024", first, window="today"), [self.ops[6]])
        self.assertEqual(self.threads(window="today", owner="all")["counts"], {"all": 3})
        # Exact means exact: no alias, no case folding, and an id that owns nothing is simply empty.
        self.assertEqual(self.threads(window="today", owner="ALL")["items"], [])
        self.assertEqual(self.threads(window="today", owner="never-existed")["counts"], {})
        for alias, canonical in desk_d.PREFIX_TO_OWNER.items():
            if alias not in desk_d.OWNERS and canonical == "ops":
                self.assertEqual(self.threads(window="today", owner=alias)["items"], [], alias)
        for bad in ("ops' OR 1=1", "__proto__", " ", "a" * 65):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.threads(owner=bad)

    def test_cursor_is_validated_and_only_for_threads(self) -> None:
        for bad in ("nope", "~", "2026-12-09T19:00:00Z~", "~7", "2026-12-09T19:00:00Z~x", "2026-12-09T19:00:00Z~" + "9" * 19, "x" * 65 + "~1"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.threads(before=bad)
        with self.assertRaises(ValueError):
            deck_views.query_recent_activity(self.d, before="2026-12-09T19:00:00Z~7", tz_name="UTC")
        # A cursor is plain data bound into the query, never syntax.
        hostile = "2026' OR '1'='1~7"
        self.assertEqual(self.threads(window="today", before=hostile)["items"], [])
        self.assertEqual(self.threads(window="today", before=hostile)["counts"], {"ops": 7, "product": 3})
        self.assertFalse(self.d.conn.in_transaction, "the read snapshot is released")

    def test_rows_counts_and_more_come_from_one_snapshot(self) -> None:
        seen = []
        real = self.d.conn

        class Spy:
            def __getattr__(self, name):
                return getattr(real, name)

            def execute(self, sql, *a):
                if "FROM t" in sql:
                    seen.append(real.in_transaction)
                return real.execute(sql, *a)

        self.d.conn = Spy()
        try:
            self.threads(window="today", limit=4)
        finally:
            self.d.conn = real
        self.assertEqual(seen, [True, True, True], "the page, its numbers and today's tab count are read in one transaction")
        self.assertFalse(real.in_transaction)

    def test_the_http_route_passes_the_cursor_and_the_exact_owner(self) -> None:
        import http.client
        import threading
        from http.server import ThreadingHTTPServer

        import deck_pwa
        import steer_config

        self.d.conn.execute("UPDATE items SET owner = 'retired-2024' WHERE owner = 'product'")
        self.d.conn.commit()
        token = "tok-history-ledger-0123456789abcdef"
        app = deck_pwa.DeckApp(db_path=Path(self.td.name) / "desk.db", token=token, dry_run_deliveries=True, now_fn=lambda: NOW,
                               config=steer_config.load_steer_config(use_starter_only=True))
        self.addCleanup(app.close)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), deck_pwa.make_handler(app))
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        def get(query):
            conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
            try:
                conn.request("GET", f"/api/recent?group=thread&window=all&{query}", headers={"Authorization": f"Bearer {token}"})
                res = conn.getresponse()
                return res.status, json.loads(res.read().decode("utf-8") or "{}")
            finally:
                conn.close()

        status, first = get("limit=4")
        self.assertEqual(status, 200, first)
        self.assertEqual(first["counts"], {"ops": 7, "retired-2024": 3})
        more = first["more"]["retired-2024"]
        from urllib.parse import quote
        status, rest = get(f"limit=4&owner=retired-2024&before={quote(more['before'], safe='')}")
        self.assertEqual(status, 200, rest)
        self.assertEqual(len(rest["items"]), more["left"])
        self.assertEqual((rest["counts"], rest["more"], rest["has_more"]), ({"retired-2024": 3}, {}, False))
        self.assertEqual(get("before=not-a-cursor")[0], 400)


class SearchTests(LedgerFixture):
    def test_search_matches_subject_body_and_reply_case_insensitively(self) -> None:
        a = self.card(subject="Checkout cache", reply="Done")
        b = self.card(subject="x", body="the CHECKOUT flow", reply="Done")
        c = self.card(subject="y", reply="steer: fix checkout")
        self.card(subject="unrelated", reply="Done")
        got = {it["code"] for it in self.threads(q="checkout", window="all")["items"]}
        self.assertEqual(got, {a, b, c})
        flat = {it["code"] for it in deck_views.query_recent_activity(self.d, q="Checkout", tz_name="UTC")["items"]}
        self.assertEqual(flat, {a, b, c})

    def test_search_finds_a_thread_by_any_turn(self) -> None:
        root = self.card(subject="Root", reply="steer: go")
        self.card(subject="Child", body="mentions zebra", reply="Done", parent=root)
        out = self.threads(q="zebra", window="all")
        self.assertEqual([(it["code"], it["turns"]) for it in out["items"]], [(root, 2)])

    def test_hostile_query_text_is_plain_text_never_syntax(self) -> None:
        hit = self.card(subject='foo"bar* (OR) -- weird', reply="Done")
        self.card(subject="foo bar", reply="Done")
        for q in ['foo"bar* (OR) --', "' OR 1=1 --", "%", "_", "NEAR(a b)", '"', "*", "a\x00b\x1f", "\\"]:
            out = self.threads(q=q, window="all")
            self.assertIsInstance(out["items"], list, q)
        self.assertEqual([it["code"] for it in self.threads(q='foo"bar*', window="all")["items"]], [hit])
        self.assertEqual(self.threads(q="%", window="all")["total"], 0, "% is not a wildcard")
        self.assertEqual(self.threads(q="' OR 1=1 --", window="all")["total"], 0)

    def test_query_is_bounded_and_cleaned(self) -> None:
        self.assertEqual(deck_views.clean_history_query("  a\x00\tb\n c  "), "a b c")
        self.assertEqual(len(deck_views.clean_history_query("x" * 300)), 120)
        with self.assertRaises(ValueError):
            deck_views.clean_history_query("x" * 5000)
        with self.assertRaises(ValueError):
            self.threads(window="yesterday")
        with self.assertRaises(ValueError):
            deck_views.query_recent_activity(self.d, group="day")
        self.assertEqual(len(deck_views._history_terms(" ".join(f"t{i}" for i in range(20)))), 6)


class OutcomeTests(LedgerFixture):
    def out(self, row, ack=None, now=NOW):
        return deck_views.history_outcome(row, ack, now)

    def test_wire_prefix_never_leaks_and_letters_become_chose(self) -> None:
        self.assertEqual(self.out({"reply_text": "A: Edge cache"}), {"type": "chose", "letter": "A", "text": "Edge cache"})
        self.assertEqual(self.out({"reply_text": "steer: B — ship it", "has_options": 1}),
                         {"type": "chose", "letter": "B", "text": "ship it"})
        o = self.out({"reply_text": "steer: check with the accounts", "resolved_at": ago(minutes=10)})
        self.assertEqual(o, {"type": "replied", "text": "check with the accounts"})
        self.assertNotIn("steer:", json.dumps(o))

    def test_ack_status_replaces_acknowledged(self) -> None:
        ack = {"status": "Promoted to production"}
        self.assertEqual(self.out({"reply_text": "Acknowledged", "kind": "notice"}, ack), {"type": "read", "text": "Promoted to production"})
        self.assertEqual(self.out({"reply_text": "Acknowledged", "kind": "notice"}), {"type": "read", "text": ""})
        self.assertEqual(self.out({"reply_text": "steer: do it", "resolved_at": ago(hours=3)}, ack), {"type": "done", "text": "Promoted to production"})
        self.assertEqual(self.out({"reply_text": "A: Go"}, ack)["status"], "Promoted to production")
        self.assertEqual(self.out({"reply_text": "Done"}), {"type": "done", "text": ""})

    def test_waiting_after_30_minutes_without_ack_or_follow_up(self) -> None:
        row = {"reply_text": "steer: check first", "resolved_at": ago(minutes=31)}
        self.assertEqual(self.out(row)["type"], "waiting")
        self.assertEqual(self.out({**row, "resolved_at": ago(minutes=29)})["type"], "replied")
        self.assertEqual(self.out({**row, "followed": True})["type"], "replied", "the agent answered with a new card")

    def test_notes_folds_and_expired(self) -> None:
        self.assertEqual(self.out({"kind": "dump", "summary": "Book dentist\nmore"}), {"type": "note", "text": "Book dentist"})
        self.assertEqual(self.out({"folded_into": "PS9", "reply_text": "Folded into PS9: dupe", "folded_title": "Newer"}),
                         {"type": "folded", "text": "Newer"})
        self.assertEqual(self.out({"status": "expired"}), {"type": "read", "text": "Expired"})

    def test_secrets_and_paths_are_redacted(self) -> None:
        o = self.out({"reply_text": "steer: check /etc/passwd now", "resolved_at": ago(minutes=1)})
        self.assertEqual(o["text"], "[redacted]")

    def test_waiting_acks_load_in_one_batch_query(self) -> None:
        codes = [self.card(subject=f"T{i}", reply="steer: go", at=ago(minutes=40 + i)) for i in range(12)]
        for c in codes[::2]:
            self.ack(c, f"status {c}")
        seen = []
        self.d.conn.set_trace_callback(seen.append)
        try:
            out = self.threads(window="all")
            flat = deck_views.query_recent_activity(self.d, tz_name="UTC")
        finally:
            self.d.conn.set_trace_callback(None)
        meta_reads = [s for s in seen if "FROM meta" in s and "waiting_ack" in s]
        self.assertEqual(len(meta_reads), 2, "one batched waiting_ack read per request (thread + flat)")
        self.assertTrue(all(" IN (" in s for s in meta_reads))
        types = {it["code"]: it["outcome"]["type"] for it in out["items"]}
        self.assertEqual(types[codes[0]], "done")
        self.assertEqual(types[codes[1]], "waiting")
        self.assertTrue(all("outcome" in it for it in flat["items"]))


class AmbiguousAckTests(LedgerFixture):
    SECRET = "Private product rollout status"

    def setUp(self) -> None:
        super().setUp()
        self.p_code = self.card(owner="product", subject="Product launch", reply="steer: ship it", at=ago(minutes=50))
        o_code = self.card(owner="ops", subject="Ops rotation", reply="steer: rotate", at=ago(minutes=45))
        # Legacy import: ops reuses the product code in another case; the ack key names only the code.
        self.d.conn.execute("UPDATE items SET code = ? WHERE code = ?", (self.p_code.lower(), o_code))
        self.d.conn.commit()
        self.ack(self.p_code, self.SECRET)
        self.u_code = self.card(owner="product", subject="Unique card", reply="steer: go", at=ago(minutes=40))
        self.ack(self.u_code, "Unique status shipped")

    def _assert_hidden(self, items, owners):
        seen = {it["owner"] for it in items if str(it["code"]).upper() == self.p_code}
        self.assertEqual(seen, owners)
        for it in items:
            self.assertNotIn(self.SECRET, json.dumps(it))

    def _unique_outcome(self, items):
        return next(it["outcome"] for it in items if str(it["code"]).upper() == self.u_code)

    def test_grouped_view_omits_cross_owner_ack(self) -> None:
        self._assert_hidden(self.threads(window="all")["items"], {"product", "ops"})
        for owner in ("product", "ops"):
            self._assert_hidden(self.threads(window="all", owner=owner)["items"], {owner})
        self.assertEqual(self._unique_outcome(self.threads(window="all")["items"]),
                         {"type": "done", "text": "Unique status shipped"})
        self.assertEqual(self._unique_outcome(self.threads(window="all", owner="product")["items"]),
                         {"type": "done", "text": "Unique status shipped"})

    def test_flat_view_omits_cross_owner_ack(self) -> None:
        flat = deck_views.query_recent_activity(self.d, tz_name="UTC")["items"]
        self._assert_hidden(flat, {"product", "ops"})
        for owner in ("product", "ops"):
            self._assert_hidden(deck_views.query_recent_activity(self.d, tz_name="UTC", owner=owner)["items"], {owner})
        self.assertEqual(self._unique_outcome(flat), {"type": "done", "text": "Unique status shipped"})
        self.assertEqual(
            self._unique_outcome(deck_views.query_recent_activity(self.d, tz_name="UTC", owner="product")["items"]),
            {"type": "done", "text": "Unique status shipped"})

    def test_ambiguity_is_checked_across_the_whole_table_not_the_page(self) -> None:
        acks = deck_views.load_waiting_acks(self.d.conn, [self.p_code, self.u_code])
        self.assertNotIn(self.p_code, acks)
        self.assertEqual(acks[self.u_code]["status"], "Unique status shipped")


class BackwardsCompatTests(LedgerFixture):
    def test_default_shape_is_unchanged_plus_outcome(self) -> None:
        self.card(subject="Ship?", reply="steer: yes please")
        out = deck_views.query_recent_activity(self.d, tz_name="UTC")
        self.assertEqual(set(out), {"items", "total", "offset", "limit", "has_more", "stats"})
        row = out["items"][0]
        for key in ("code", "kind", "owner", "status", "subject", "summary", "reply_text", "resolved_at"):
            self.assertIn(key, row)
        self.assertEqual(row["reply_text"], "steer: yes please", "stored text unchanged for old clients")
        self.assertEqual(row["outcome"]["text"], "yes please")


if __name__ == "__main__":
    unittest.main()
