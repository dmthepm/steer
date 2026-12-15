#!/usr/bin/env python3
"""HS432: /api/recent Workspace ledger — group=thread rollup, window=, q= search, and the derived outcome."""

from __future__ import annotations

import datetime as dt
import http.client
import json
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_pwa  # noqa: E402
import deck_views  # noqa: E402
import desk_d  # noqa: E402
import steer_config  # noqa: E402

# Wednesday 9 Dec 2026, 20:00 UTC (noon in Los Angeles; the tests pin tz_name="UTC" for exact day edges).
NOW = dt.datetime(2026, 12, 9, 20, 0, tzinfo=dt.timezone.utc)
TOKEN = "tok-history-ledger-0123456789abcdef"


def ago(**kw) -> str:
    return desk_d.iso_utc(NOW - dt.timedelta(**kw))


def serve(test: unittest.TestCase, state_dir: str, app=None):
    """A real Deck HTTP server on loopback over the fixture's database (UTC days, like the fixture). Returns get(path)."""
    patcher = mock.patch.object(deck_pwa, "LOCAL_TZ_NAME", "UTC")
    patcher.start()
    test.addCleanup(patcher.stop)
    if app is None:
        app = deck_pwa.DeckApp(db_path=Path(state_dir) / "desk.db", token=TOKEN, dry_run_deliveries=True, now_fn=lambda: NOW,
                               config=steer_config.load_steer_config(use_starter_only=True))
        test.addCleanup(app.close)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), deck_pwa.make_handler(app))
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    test.addCleanup(thread.join, 2)
    test.addCleanup(srv.server_close)
    test.addCleanup(srv.shutdown)

    def get(path: str, post=None):
        """GET `path`, or POST the JSON body `post` to it."""
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
        try:
            if post is None:
                conn.request("GET", path, headers={"Authorization": f"Bearer {TOKEN}"})
            else:
                conn.request("POST", path, body=json.dumps(post).encode("utf-8"),
                             headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"})
            res = conn.getresponse()
            return res.status, json.loads(res.read().decode("utf-8") or "{}")
        finally:
            conn.close()

    return get


class LedgerFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory()
        # Register LIFO cleanups so subclass apps and HTTP servers stop before desk.db and self.td are removed.
        self.addCleanup(self.td.cleanup)
        self.d = desk_d.DeskDaemon(Path(self.td.name) / "desk.db", now_fn=lambda: NOW)
        self.addCleanup(self.d.close)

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

    def ack(self, code, status_text, *, done=False):
        payload = {"status": status_text, "done": done, "at": ago(minutes=1), "history": [{"status": status_text, "at": ago(minutes=1)}]}
        self.d.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (f"waiting_ack:{code}", json.dumps(payload)))
        self.d.conn.commit()

    def threads(self, **kw):
        kw.setdefault("tz_name", "UTC")
        return deck_views.query_recent_activity(self.d, group="thread", **kw)


class RangeBoundaryTests(LedgerFixture):
    def test_server_range_boundary_in_state_and_ledger_uses_configured_zone(self):
        # The UTC device stays on the same day when Los Angeles crosses midnight.
        clock = [dt.datetime(2026, 12, 11, 7, 59, 50, tzinfo=dt.timezone.utc)]
        app = deck_pwa.DeckApp(db_path=Path(self.td.name) / "desk.db", token=TOKEN,
                               dry_run_deliveries=True, now_fn=lambda: clock[0],
                               config=steer_config.load_steer_config(use_starter_only=True))
        self.addCleanup(app.close)
        with mock.patch.object(deck_pwa, "LOCAL_TZ_NAME", "America/Los_Angeles"):
            for now, expected in [
                (clock[0], "2026-12-11T08:00:00Z"),
                (clock[0] + dt.timedelta(seconds=11), "2026-12-12T08:00:00Z"),
                (dt.datetime(2026, 3, 8, 8, tzinfo=dt.timezone.utc), "2026-03-09T07:00:00Z"),
                (dt.datetime(2026, 11, 1, 7, tzinfo=dt.timezone.utc), "2026-11-02T08:00:00Z"),
            ]:
                with self.subTest(now=now):
                    clock[0] = now
                    state = app.get_state()
                    page = app.get_recent_activity(group="thread", window="today")
                    self.assertEqual(state.get("history_range_ends_at"), expected)
                    self.assertEqual(page.get("history_range_ends_at"), expected)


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

    def test_settled_note_survives_retitle_followup_and_local_midnight(self):
        root = self.card(kind="dump", subject="Release timing", body="When can we launch?\nMore detail", at=ago(hours=13))
        self.d.conn.execute("INSERT INTO meta VALUES (?, '1')", (f"dismissed_waiting:{root}",))
        self.d.conn.commit()
        self.assertEqual(self.threads(window="today", tz_name="America/Los_Angeles")["total"], 0)
        last = self.card(kind="notice", subject="Build is green", parent=root, reply="Acknowledged")
        for filters in (dict(window="today"), dict(window="week", owner="product"), dict(window="all", q="launch")):
            page = self.threads(tz_name="America/Los_Angeles", **filters)
            self.assertEqual(page["counts"], {"product": 1})
            row, = page["items"]
            self.assertEqual((row["code"], row["last_code"], row["title"]), (root, last, "Build is green"))
            self.assertEqual(row["root_note"], "When can we launch?")
            self.assertEqual(row["outcome"]["type"], "read")

    def test_root_note_uses_history_redaction_and_omits_unarchived_bodies(self):
        for status in ("open", "held", "delivered"):
            root = self.card(kind="dump", status=status, subject="Review", body="/tmp/private/file.txt")
            self.card(kind="notice", parent=root, subject="Reviewed", reply="Acknowledged")
            row = next(r for r in self.threads(window="all")["items"] if r["code"] == root)
            self.assertNotIn("private/file", json.dumps(row))
            if status != "delivered":
                self.assertNotIn("root_note", row)

    def test_unarchived_dump_bodies_never_supply_titles(self):
        for status in ("open", "held"):
            root = self.card(kind="dump", status=status, subject=desk_d.DUMP_SUBJECT_SENTINEL,
                             body=" " * 145 + "Unarchived operator words")
            self.card(kind="notice", parent=root, subject="Reviewed", reply="Acknowledged")
            row = next(r for r in self.threads(window="all")["items"] if r["code"] == root)
            self.assertNotIn("Unarchived", json.dumps(row))
            self.assertEqual(row["root_subject"], "Thought dump")
            self.assertNotIn("root_note", row)

    def test_note_screens_the_whole_operator_line_before_spending_its_140_characters(self):
        for context in (False, True):
            header = "Re: Service " + "a" * 130 + "\n" if context else ""
            for suffix in (" /tmp/private/example", " more words"):
                text = "A" * 144 + suffix
                root = self.card(kind="dump", subject="Review", body=header + text + "\nSecond line")
                if context:
                    self.d.conn.execute("UPDATE items SET context_ref = ? WHERE code = ?", ('{"kind":"team","id":"ops"}', root))
                    self.d.conn.commit()
                self.card(kind="notice", parent=root, subject="Reviewed", reply="Acknowledged")
                row = next(r for r in self.threads(window="all")["items"] if r["code"] == root)
                expected = "[redacted]" if "private" in suffix else "A" * 139 + "…"
                self.assertEqual(row["root_note"], expected)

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

    def test_all_time_totals_cover_the_full_ledger_and_keep_earlier_compatible(self) -> None:
        full = self.threads(window="all", limit=50)
        first = self.threads(window="all", limit=1)
        self.assertEqual(full["total"], 9)
        self.assertEqual(first["total"], len(full["items"]))
        self.assertEqual(first["counts"], full["counts"])
        for owner, total in first["counts"].items():
            self.assertEqual(total, sum(row["owner"] == owner for row in full["items"]))
        get = serve(self, self.td.name)
        status, all_time = get("/api/recent?group=thread&window=all&limit=1")
        self.assertEqual(status, 200)
        self.assertEqual((all_time["total"], all_time["counts"]), (9, full["counts"]))
        status, earlier = get("/api/recent?group=thread&window=earlier&limit=1")
        self.assertEqual(status, 200)
        self.assertEqual((earlier["total"], earlier["counts"]), (1, {"ops": 1}))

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

    def test_full_counts_and_all_rows_beyond_response_ceiling(self) -> None:
        for i in range(125):
            self.card(owner="product", subject=f"Completed {i}", reply="Done")
        first = self.threads(window="today", limit=9999)
        self.assertEqual(first["limit"], 50)
        self.assertEqual(len(first["items"]), 50)
        self.assertEqual(first["counts"], {"ops": 3, "product": 126})
        self.assertEqual(first["total"], 129)
        for owner, total in first["counts"].items():
            shown = {r["code"] for r in first["items"] if r["owner"] == owner}
            more = first["more"].get(owner)
            while more:
                page = self.threads(window="today", owner=owner, before=more["before"], limit=9999)
                self.assertEqual(page["counts"], {owner: total})
                self.assertLessEqual(len(page["items"]), 50)
                self.assertFalse(shown & {r["code"] for r in page["items"]})
                shown.update(r["code"] for r in page["items"])
                more = page["more"].get(owner)
            self.assertEqual(len(shown), total)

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
            self.assertNotIn("stale", page, "the ledger did not change, so the cursor is honoured")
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
        # two rows short of its total. Round 3: a cursor belongs to one generation of the card's ledger. Ops changed,
        # so its cursor is refused (never a 7-row card under a 9), and the fresh page 1 pages to exactly the new total.
        first = self.threads(window="today", limit=4)
        fresh = [self.card(owner="ops", subject=f"new {i}", reply="Done", at=ago(minutes=1 + i)) for i in range(2)]
        late = self.threads(window="today", owner="ops", before=first["more"]["ops"]["before"], limit=2)
        self.assertEqual((late.get("stale"), late["items"], late["more"], late["has_more"]), (True, [], {}, False))
        self.assertEqual(late["counts"], {"ops": 9}, "the total stays the server's: it now includes the two arrivals")
        again = self.threads(window="today", limit=4)
        shown = [it["code"] for it in again["items"] if it["owner"] == "ops"]
        self.assertEqual(shown + self.page_all("ops", again, window="today", limit=2), fresh + self.ops, "no row repeated, none skipped")
        # Product did not change, so its cursor from the first page still pages its card to the end.
        p_shown = [it["code"] for it in first["items"] if it["owner"] == "product"]
        self.assertEqual(p_shown + self.page_all("product", first, window="today", limit=2), self.product)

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
        gen = "0123456789abcdef"
        good = f"2026-12-09T19:00:00Z~7~{gen}"
        for bad in ("nope", "~", "~~", "2026-12-09T19:00:00Z~", "~7", "2026-12-09T19:00:00Z~x", "2026-12-09T19:00:00Z~7",
                    f"2026-12-09T19:00:00Z~x~{gen}", f"~7~{gen}", "2026-12-09T19:00:00Z~7~", "2026-12-09T19:00:00Z~7~xyz",
                    f"2026-12-09T19:00:00Z~7~{gen.upper()}", f"2026-12-09T19:00:00Z~7~{gen}0", f"{good}~{gen}",
                    f"2026-12-09T19:00:00Z~{'9' * 19}~{gen}", f"{'x' * 65}~1~{gen}"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.threads(owner="ops", before=bad)
        with self.assertRaises(ValueError):
            deck_views.query_recent_activity(self.d, owner="ops", before=good, tz_name="UTC")
        with self.assertRaises(ValueError):
            self.threads(window="today", before=good)  # a cursor is one card's: it needs that card's owner
        # A cursor is plain data bound into the query, never syntax. One the server did not cut is simply refused.
        for forged in (good, f"2026' OR '1'='1~7~{gen}"):
            out = self.threads(window="today", owner="ops", before=forged)
            self.assertEqual((out.get("stale"), out["items"], out["more"], out["counts"]), (True, [], {}, {"ops": 7}), forged)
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


class RoundThreeLedgerTests(LedgerFixture):
    """D422 round 3, finding 2: a card's continuation is served only from the ledger its cursor was cut from."""

    def setUp(self) -> None:
        super().setUp()
        # ops: 7 threads, product: 3, all inside today, newest first by minute.
        self.ops = [self.card(owner="ops", subject=f"ops {i}", reply="Done", at=ago(minutes=10 + i)) for i in range(7)]
        self.product = [self.card(owner="product", subject=f"product {i}", reply="Done", at=ago(minutes=5 + 20 * i)) for i in range(3)]

    def walk(self, owner, *, between=None, limit=4, **kw):
        """The threads a client ends up showing in one card: page 1, then that card's Load more until the server says
        nothing is left. A refused (stale) cursor drops everything and starts again from page 1, as both clients do.
        `between` runs once, after the first page 1: what happens on the server while the reader looks at it."""
        for _ in range(4):
            first = self.threads(limit=limit, **kw)
            if between:
                between()
                between = None
            codes = [it["code"] for it in first["items"] if it["owner"] == owner]
            more, stale = first["more"].get(owner), False
            while more and not stale:
                page = self.threads(owner=owner, before=more["before"], limit=limit, **kw)
                stale = page.get("stale") is True
                codes += [it["code"] for it in page["items"]]
                more = page["more"].get(owner)
            if not stale:
                return codes
        self.fail("the ledger never settled")

    def test_a_follow_up_on_a_thread_not_shown_yet_never_strands_it(self) -> None:
        # The reported case: page 1 shows 3 of ops' 7 threads. A follow-up then lands on one of the other 4, which
        # moves it above the cursor. Paging on from that cursor reached 6 of the 7 and left no button for the last.
        first = self.threads(window="today", limit=4)
        cursor = first["more"]["ops"]["before"]
        self.assertRegex(cursor, r"^2026-12-09T19:4\d:00Z~\d+~[0-9a-f]{16}$", "position, then the ledger's generation")
        self.assertNotEqual(cursor, first["more"]["product"]["before"], "each workspace has its own generation")
        unseen = self.ops[5]
        self.assertNotIn(unseen, [it["code"] for it in first["items"]])
        self.card(owner="ops", subject="follow-up", reply="Done", at=ago(minutes=1), parent=unseen)
        late = self.threads(window="today", owner="ops", before=cursor, limit=50)
        self.assertEqual((late.get("stale"), late["items"], late["more"], late["has_more"]), (True, [], {}, False),
                         "the cursor is refused whole: no partial page, no button that cannot reach the rest")
        self.assertEqual(late["counts"], {"ops": 7})
        # Product's ledger did not change: its cursor from the same page 1 is still honoured.
        p_shown = [it["code"] for it in first["items"] if it["owner"] == "product"]
        rest = self.threads(window="today", owner="product", before=first["more"]["product"]["before"], limit=50)
        self.assertNotIn("stale", rest)
        self.assertEqual(p_shown + [it["code"] for it in rest["items"]], self.product)
        # What the reader ends up with, when a second follow-up lands while they look at page 1: all 7, each once.
        moved = self.ops[6]
        got = self.walk("ops", window="today",
                        between=lambda: self.card(owner="ops", subject="again", reply="Done", at=ago(seconds=30), parent=moved))
        self.assertEqual(got, [moved, unseen] + self.ops[:5], "every original thread is reachable, newest first")
        self.assertEqual(self.threads(window="today")["counts"]["ops"], len(got), "and the card's number is its rows")

    def test_any_change_to_the_card_refuses_its_cursor(self) -> None:
        cut = lambda: self.threads(window="today", limit=4)["more"]["ops"]["before"]  # noqa: E731
        stale = lambda cur: self.threads(window="today", owner="ops", before=cur).get("stale", False)  # noqa: E731
        cur = cut()
        self.assertFalse(stale(cur))
        self.assertFalse(stale(cur), "reading changes nothing: the same cursor pages again")
        new = self.card(owner="ops", subject="arrives", reply="Done", at=ago(minutes=2))  # a thread arrives
        self.assertTrue(stale(cur))
        cur = cut()
        self.card(owner="ops", subject="grows", reply="Done", at=ago(minutes=30), parent=self.ops[0])  # a shown thread grows
        self.assertTrue(stale(cur))
        cur = cut()
        self.d.conn.execute("UPDATE items SET status = 'open' WHERE code = ?", (new,))  # a thread leaves (undo)
        self.d.conn.commit()
        self.assertTrue(stale(cur))
        cur = cut()
        self.d.conn.execute("UPDATE items SET resolved_at = ? WHERE code = ?", (ago(minutes=11, seconds=30), self.ops[6]))  # one moves
        self.d.conn.commit()
        self.assertTrue(stale(cur))
        cur = cut()
        self.card(owner="product", subject="elsewhere", reply="Done", at=ago(minutes=1))  # another workspace: not this card's
        self.card(owner="ops", subject="still open", status="open", at=ago(minutes=1))  # an open card is not history
        self.assertFalse(stale(cur))

    def test_a_today_cursor_is_refused_after_midnight_and_a_week_cursor_is_not(self) -> None:
        # The reported case: the reader pages Today across midnight. The continuation counted the new day (nothing)
        # while the client kept yesterday's rows under it.
        today = self.threads(window="today", limit=4)
        week = self.threads(window="week", limit=4)
        self.d.now_fn = lambda: NOW + dt.timedelta(hours=5)  # 01:00 on the 10th (the tests pin UTC days)
        late = self.threads(window="today", owner="ops", before=today["more"]["ops"]["before"])
        self.assertEqual((late.get("stale"), late["items"], late["counts"], late["more"], late["total"]), (True, [], {}, {}, 0))
        fresh = self.threads(window="today")
        self.assertNotIn("stale", fresh)
        self.assertEqual((fresh["items"], fresh["counts"], fresh["more"]), ([], {}, {}), "page 1 of the new day")
        # This week holds the very same threads on the 10th, so its cursor is still good and pages to the end.
        shown = [it["code"] for it in week["items"] if it["owner"] == "ops"]
        rest, more = [], week["more"]["ops"]
        while more:
            page = self.threads(window="week", owner="ops", before=more["before"], limit=2)
            self.assertNotIn("stale", page)
            rest += [it["code"] for it in page["items"]]
            more = page["more"].get("ops")
        self.assertEqual(shown + rest, self.ops)
        # A range whose edge moved past a thread is another ledger: Earlier gains the 4th at the next midnight.
        old = self.card(owner="ops", subject="the 4th", reply="Done", at="2026-12-04T12:00:00Z")
        self.card(owner="ops", subject="november", reply="Done", at="2026-11-20T12:00:00Z")
        self.card(owner="ops", subject="october", reply="Done", at="2026-10-20T12:00:00Z")
        earlier = self.threads(window="earlier", limit=1)
        self.assertEqual((earlier["counts"], earlier["more"]["ops"]["left"]), ({"ops": 2}, 1))
        self.d.now_fn = lambda: NOW + dt.timedelta(hours=29)  # 01:00 on the 11th
        moved = self.threads(window="earlier", owner="ops", before=earlier["more"]["ops"]["before"])
        self.assertEqual((moved.get("stale"), moved["items"], moved["counts"]), (True, [], {"ops": 3}))
        self.assertEqual(self.threads(window="earlier", limit=1)["items"][0]["code"], old)

    def test_the_http_route_says_stale(self) -> None:
        get = serve(self, self.td.name)
        status, first = get("/api/recent?group=thread&window=today&limit=4")
        self.assertEqual(status, 200, first)
        cursor = quote(first["more"]["ops"]["before"], safe="")
        self.card(owner="ops", subject="follow-up", reply="Done", at=ago(minutes=1), parent=self.ops[5])
        status, late = get(f"/api/recent?group=thread&window=today&limit=4&owner=ops&before={cursor}")
        self.assertEqual((status, late.get("stale"), late["items"], late["more"]), (200, True, [], {}))
        self.assertEqual(get(f"/api/recent?group=thread&window=today&before={cursor}")[0], 400, "a cursor needs its card's owner")


class DetailOwnerTests(LedgerFixture):
    """D422 round 3, finding 1: Detail opens the row's own workspace; a code two workspaces share is never guessed."""

    def setUp(self) -> None:
        super().setUp()
        self.shared = self.card(owner="product", subject="Product twin", reply="steer: go", at=ago(minutes=50))
        self.card(owner="product", subject="Product turn", reply="Done", at=ago(minutes=9), parent=self.shared)
        o_root = self.card(owner="ops", subject="Ops twin", reply="steer: go", at=ago(minutes=40))
        o_kid = self.card(owner="ops", subject="Ops turn", reply="Done", at=ago(minutes=3), parent=o_root)
        # Legacy import: the ops root reuses the product root's code (codes are matched case-insensitively).
        self.d.conn.execute("UPDATE items SET code = ? WHERE code = ?", (self.shared.lower(), o_root))
        self.d.conn.execute("UPDATE items SET parent_code = ? WHERE code = ?", (self.shared.lower(), o_kid))
        self.d.conn.commit()
        self.solo = self.card(owner="personal", subject="Solo", reply="Done", at=ago(minutes=20))
        self.ack(self.shared, "Whose status is this?")
        self.ack(self.solo, "Booked")
        self.app = deck_pwa.DeckApp(db_path=Path(self.td.name) / "desk.db", token=TOKEN, dry_run_deliveries=True,
                                    now_fn=lambda: NOW, config=steer_config.load_steer_config(use_starter_only=True))
        self.addCleanup(self.app.close)

    TWINS = {"ops": ["Ops twin", "Ops turn"], "product": ["Product twin", "Product turn"]}

    def test_each_history_row_opens_its_own_workspace_and_its_own_thread(self) -> None:
        rows = [it for it in self.threads(window="all")["items"] if it["root_code"] == self.shared]
        self.assertEqual(sorted(r["owner"] for r in rows), ["ops", "product"], "one row per workspace, same code")
        for row in rows:
            item = self.app.get_item(row["root_code"], owner=row["owner"])
            self.assertEqual((item["owner"], item["subject"]), (row["owner"], self.TWINS[row["owner"]][0]))
            self.assertEqual([e["subject"] for e in item["thread"]], self.TWINS[row["owner"]], "the thread is that workspace's")
            self.assertIsNone(item["waiting_ack"], "a status keyed by the bare code is not shown on either twin")

    def test_a_shared_code_without_a_workspace_is_refused_not_guessed(self) -> None:
        for code in (self.shared, self.shared.lower()):
            with self.subTest(code=code), self.assertRaises(deck_pwa.AmbiguousCardCode):
                self.app.get_item(code)
        solo = self.app.get_item(self.solo)
        self.assertEqual((solo["owner"], solo["waiting_ack"]["status"]), ("personal", "Booked"), "a code of one card opens as before")
        self.assertEqual(self.app.get_item(self.solo, owner="personal")["subject"], "Solo")
        # Exact means exact: another workspace, another case and an unknown id all find nothing.
        for owner in ("ops", "PERSONAL", "never-existed"):
            self.assertIsNone(self.app.get_item(self.solo, owner=owner), owner)
        self.assertIsNone(self.app.get_item(self.shared, owner="personal"))
        for bad in ("", " ", "ops' OR 1=1", "__proto__", "a" * 65):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.app.get_item(self.shared, owner=bad)

    def test_the_http_route_takes_the_rows_workspace(self) -> None:
        get = serve(self, self.td.name, self.app)
        for owner, (subject, _turn) in self.TWINS.items():
            status, item = get(f"/api/item/{self.shared}?owner={owner}")
            self.assertEqual((status, item.get("owner"), item.get("subject")), (200, owner, subject))
        self.assertEqual(get(f"/api/item/{self.shared}"), (409, {"error": "ambiguous code"}))
        self.assertEqual(get(f"/api/item/{self.shared}?owner=personal")[0], 404)
        self.assertEqual(get(f"/api/item/{self.shared}?owner=a%20b"), (400, {"error": "invalid owner"}))
        self.assertEqual(get(f"/api/item/{self.solo}")[1].get("owner"), "personal")
        self.assertEqual(get(f"/api/item/{self.solo}?owner=ops")[0], 404)


class RoundFourFixture(LedgerFixture):
    def setUp(self) -> None:
        super().setUp()
        self.app = deck_pwa.DeckApp(db_path=Path(self.td.name) / "desk.db", token=TOKEN, dry_run_deliveries=True,
                                    now_fn=lambda: NOW, config=steer_config.load_steer_config(use_starter_only=True))
        self.addCleanup(self.app.close)

    def open_card(self, owner, subject, kind="action"):
        return self.d.create_item(owner=owner, target_agent=f"{owner}-orchestrator", kind=kind, subject=subject, body="b")["code"]

    def twin(self, code, of, owner=None):
        """A legacy import: the card `code` now carries the code of `of` in another case (codes match
        case-insensitively), and optionally an owner id that today's config does not hold."""
        self.d.conn.execute("UPDATE items SET parent_code = ? WHERE UPPER(parent_code) = ?", (of.lower(), code))
        self.d.conn.execute("UPDATE items SET code = ? WHERE code = ?", (of.lower(), code))
        if owner:
            self.d.conn.execute("UPDATE items SET owner = ? WHERE code = ? OR parent_code = ?", (owner, of.lower(), of.lower()))
        self.d.conn.commit()

    def park_meta(self, code):
        self.d.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (f"parked_action:{code}", ago(minutes=2)))
        self.d.conn.commit()


class SharedCodeAckAndThreadTests(RoundFourFixture):
    """D422 round 4, findings 2 and 3: two archived workspaces whose ids differ only in case (`Ops`, `ops`) are two
    workspaces. A status keyed by the code they share is shown on neither, and each keeps its own thread."""

    SECRET = "Rotated the ops signing key"
    TURNS = {"ops": ["ops root", "ops turn"], "Ops": ["Ops root", "Ops turn"]}

    def setUp(self) -> None:
        super().setUp()
        self.code = self.card(owner="ops", subject="ops root", reply="steer: go", at=ago(minutes=50))
        self.card(owner="ops", subject="ops turn", reply="steer: and then?", at=ago(minutes=9), parent=self.code)
        cap = self.card(owner="ops", subject="Ops root", reply="steer: go", at=ago(minutes=40))
        self.card(owner="ops", subject="Ops turn", reply="steer: and then?", at=ago(minutes=3), parent=cap)
        self.twin(cap, self.code, owner="Ops")
        self.assertNotIn("Ops", desk_d.OWNERS)
        self.ack(self.code, self.SECRET)  # waiting_ack:<CODE>: the key cannot say which of the two it belongs to
        self.solo = self.card(owner="personal", subject="Solo", reply="steer: go", at=ago(minutes=20))
        self.ack(self.solo, "Booked")

    def test_a_bare_code_ack_is_shown_on_neither_twin_whatever_the_owners_case(self) -> None:
        # On a6cab3d the ambiguity check counted DISTINCT LOWER(owner): `Ops` and `ops` folded to one workspace, so
        # the same status appeared on both cards.
        acks = deck_views.load_waiting_acks(self.d.conn, [self.code, self.solo])
        self.assertEqual({c: a["status"] for c, a in acks.items()}, {self.solo: "Booked"})
        self.assertIsNone(deck_views.load_item_waiting_ack(self.d.conn, self.code))
        rows = self.threads(window="all")["items"]
        self.assertEqual(sorted(r["owner"] for r in rows if r["root_code"] == self.code), ["Ops", "ops"])
        flat = deck_views.query_recent_activity(self.d, tz_name="UTC")["items"]
        per_owner = [it for own in ("ops", "Ops") for it in self.threads(window="all", owner=own)["items"]]
        detail = [self.app.get_item(self.code, owner=own) for own in ("ops", "Ops")]
        self.assertEqual([it["waiting_ack"] for it in detail], [None, None])
        self.assertNotIn(self.SECRET, json.dumps([rows, flat, per_owner, detail]))
        self.assertEqual(self.app.get_item(self.solo)["waiting_ack"]["status"], "Booked", "a code of one card keeps its status")
        self.assertEqual(next(r["outcome"] for r in rows if r["code"] == self.solo), {"type": "working", "text": "Booked"})
        self.assertEqual(deck_views.shared_codes(self.d.conn, [self.code, self.code.lower(), self.solo]), {self.code})

    def test_the_working_list_follows_the_same_rule(self) -> None:
        # Working lists a card until its agent answers with a new one, so these twins have no turns under them.
        code = self.card(owner="product", subject="product waits", reply="steer: go", at=ago(minutes=30))
        self.twin(self.card(owner="ops", subject="ops waits", reply="steer: go", at=ago(minutes=31)), code)
        self.ack(code, self.SECRET)
        waiting = {(w["owner"], w["code"].upper()): w["waiting_ack"] for w in
                   deck_views.load_waiting_items(self.d.conn, cutoff=ago(days=2), working_starts_provider=None)}
        self.assertEqual(waiting[("personal", self.solo)]["status"], "Booked")
        self.assertEqual({k: v for k, v in waiting.items() if k[1] == code}, {("product", code): None, ("ops", code): None},
                         "both twins are listed, and neither carries the status keyed by the code they share")

    def test_each_archived_owner_keeps_its_own_thread(self) -> None:
        # On a6cab3d the walk asked today's config (`owner not in OWNERS`): `Ops` got 0 turns, `ops` got 2.
        for owner, subjects in self.TURNS.items():
            item = self.app.get_item(self.code, owner=owner)
            self.assertEqual((item["owner"], item["subject"]), (owner, subjects[0]))
            self.assertEqual([e["subject"] for e in item["thread"]], subjects, f"{owner}: its own two turns, nobody else's")
        get = serve(self, self.td.name, self.app)
        for owner, subjects in self.TURNS.items():
            status, item = get(f"/api/item/{self.code}?owner={owner}")
            self.assertEqual((status, [e["subject"] for e in item["thread"]]), (200, subjects))
        # A retired id walks too; an id that is not id-shaped is never bound into the walk.
        old = self.card(owner="product", subject="retired root", reply="steer: go", at=ago(hours=5))
        self.card(owner="product", subject="retired turn", reply="Done", at=ago(hours=4), parent=old)
        self.d.conn.execute("UPDATE items SET owner = 'retired-2024' WHERE code = ? OR parent_code = ?", (old, old))
        self.d.conn.commit()
        self.assertEqual([e["subject"] for e in self.app.get_item(old, owner="retired-2024")["thread"]], ["retired root", "retired turn"])
        self.assertEqual(deck_views.attach_thread(self.d, {"id": 1, "owner": "a b", "code": old})["thread"], [])
        self.assertEqual(deck_views.attach_thread(self.d, {"id": 1, "owner": None, "code": old})["thread"], [])


class SharedCodeParkedTests(RoundFourFixture):
    """D422 round 4, finding 2 (parked): parked_action:<CODE> names no workspace either."""

    def test_bare_code_parked_meta_is_shown_on_neither_twin(self) -> None:
        code = self.open_card("product", "Product action")
        self.twin(self.open_card("ops", "Ops action"), code)
        solo = self.open_card("personal", "Solo action")
        self.park_meta(code)
        self.park_meta(solo)
        # On a6cab3d Detail read the bare key for whichever row it had resolved: both twins said parked.
        for owner in ("product", "ops"):
            item = self.app.get_item(code, owner=owner)
            self.assertEqual((item["owner"], item["parked"], item.get("parked_at")), (owner, False, None))
        self.assertIsNone(deck_views.load_item_parked_at(self.d.conn, code.lower()))
        self.assertEqual((self.app.get_item(solo)["parked"], self.app.get_item(solo)["parked_at"]), (True, ago(minutes=2)))


class ExactRowWriteTests(RoundFourFixture):
    """D422 round 4, finding 4: a write binds the exact row or is refused. Nothing lands on "the first match"."""

    def setUp(self) -> None:
        super().setUp()
        self.code = self.open_card("product", "Product twin")
        self.twin(self.open_card("ops", "Ops twin"), self.code)
        self.solo = self.open_card("personal", "Solo")

    def state(self):
        rows = [tuple(r) for r in self.d.conn.execute(
            "SELECT code, owner, status, decision_id, reply_text, snoozed_until, parent_code FROM items ORDER BY id")]
        meta = [tuple(r) for r in self.d.conn.execute("SELECT key FROM meta WHERE key NOT LIKE 'code_seq:%' ORDER BY key")]
        return rows, meta, self.d.conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0]

    def test_a_follow_up_parent_is_looked_up_inside_the_selected_team(self) -> None:
        # On a6cab3d the parent was the first row by code (Product's); the owner was checked afterwards, so Product
        # succeeded and Ops was refused for its own card.
        for owner in ("product", "ops"):
            parent = self.d.resolve_dump_parent(self.code, owner)
            self.assertEqual((parent["owner"], parent["code"].upper()), (owner, self.code))
            self.assertEqual(self.d.resolve_dump_parent(self.code.lower(), owner)["owner"], owner)
        with self.assertRaises(deck_pwa.AmbiguousCardCode):
            self.d.resolve_dump_parent(self.code)  # no team selected: a shared code is nobody's
        for owner in ("personal", "never-existed"):
            with self.subTest(owner=owner), self.assertRaisesRegex(ValueError, "does not belong to the selected team"):
                self.d.resolve_dump_parent(self.code, owner)
        self.assertEqual(self.d.resolve_dump_parent(self.solo)["owner"], "personal", "a code of one card needs no team")
        # End to end: the follow-up is created in the selected team, under that team's card.
        for owner in ("ops", "product"):
            res = self.app.submit_dump(f"follow up for {owner}", owner=owner, parent_code=self.code)
            self.assertEqual([(r["action"], r["owner"]) for r in res["routes"]], [("route", owner)], res)
            child = self.d.conn.execute("SELECT owner, kind, UPPER(parent_code) AS p FROM items WHERE code = ?",
                                        (res["routes"][0]["code"],)).fetchone()
            self.assertEqual(tuple(child), (owner, "dump", self.code))

    def test_every_detail_write_refuses_a_shared_code(self) -> None:
        code, d = self.code, self.d
        ops_id = d.conn.execute("SELECT id FROM items WHERE owner = 'ops'").fetchone()[0]
        writes = {
            "decide": lambda c: d.decide_item(c, "done"),
            "snooze": lambda c: d.snooze_item(c, ago(hours=-3)),
            "unsnooze": lambda c: d.unsnooze_item(c),
            "park": lambda c: d.park_action_item(c, True),
            "undo": lambda c: d.undo_decision(c, decision_id="0123456789abcdef"),
            "nudge": lambda c: d.nudge_waiting_item(c),
            "fix and resend": lambda c: d.flag_fix_resend(c, "wrong file"),
            "alert closeout": lambda c: d.request_sentry_closeout(c),
            "dump undo": lambda c: d.undo_dumps([c], undo_token="0123456789abcdef"),
            "dismiss": lambda c: self.app.dismiss_waiting(c),
            "agent ack": lambda c: d.ack_item(owner="ops", code=c, status_text="on it"),
            "agent fold": lambda c: d.fold_items(owner="ops", fold_codes=[self.solo], into_code=c),
        }
        before = self.state()
        # On a6cab3d decide, snooze and park took the first open match (Product's) for either workspace's tap.
        for name, write in writes.items():
            for key in (code, code.lower(), str(ops_id)):
                if key.isdigit() and name in ("fix and resend", "dismiss", "agent ack", "agent fold"):
                    continue  # these take a code only
                with self.subTest(write=name, key=key), self.assertRaises(deck_pwa.AmbiguousCardCode):
                    write(key)
                self.assertEqual(self.state(), before, f"{name}: nothing was written")
                self.assertFalse(d.conn.in_transaction, name)
        # The same holds when only one twin is still open: an archived twin's Detail never reaches the open one.
        d.conn.execute("UPDATE items SET status = 'delivered', resolved_at = ? WHERE owner = 'product' AND code = ?", (ago(minutes=5), code))
        d.conn.commit()
        before = self.state()
        for name in ("decide", "snooze", "park"):
            with self.subTest(one_open=name), self.assertRaises(deck_pwa.AmbiguousCardCode):
                writes[name](code)
        self.assertEqual(self.state(), before)
        # A code typed in a dump names no card when two rows share it: it is never applied as a decision.
        d.ingest_inbound(rowid=9001, text=f"{code} yes")
        self.assertEqual([tuple(r) for r in d.conn.execute("SELECT status, reply_text FROM items WHERE UPPER(code) = ? ORDER BY id", (code,))],
                         [("delivered", None), ("open", None)])
        # The resolver itself: the workspace picks the row, and a row id never resolves to its twin.
        rid = {r["owner"]: r["id"] for r in d.conn.execute("SELECT id, owner FROM items WHERE UPPER(code) = ?", (code,))}
        for owner, other in (("product", "ops"), ("ops", "product")):
            self.assertEqual(desk_d.resolve_item_row(d.conn, code, owner)["id"], rid[owner])
            self.assertEqual(desk_d.resolve_item_row(d.conn, str(rid[owner]), owner, by_id=True)["owner"], owner)
            self.assertIsNone(desk_d.resolve_item_row(d.conn, str(rid[owner]), other, by_id=True))
        self.assertIsNone(desk_d.resolve_item_row(d.conn, code, "Ops"), "exact means exact: no case folding")
        self.assertIsNone(desk_d.resolve_item_row(d.conn, str(rid["ops"])), "digits are a code unless by_id is asked for")
        # A code of one card still works, by code in any case and by row id.
        self.assertTrue(d.park_action_item(self.solo.lower(), True)["parked"])
        solo_id = d.conn.execute("SELECT id FROM items WHERE code = ?", (self.solo,)).fetchone()[0]
        self.assertEqual(d.decide_item(str(solo_id), "done")["code"], self.solo)

    def test_the_http_routes_refuse_a_shared_code(self) -> None:
        get = serve(self, self.td.name, self.app)
        before = self.state()
        for path, body in (("/api/decide", {"code": self.code, "decision": "done"}),
                           ("/api/snooze", {"code": self.code, "preset": "1h"}),
                           (f"/api/item/{self.code}/park", {"parked": True}),
                           ("/api/waiting/nudge", {"code": self.code}),
                           ("/api/waiting/dismiss", {"code": self.code}),
                           ("/api/card/fix-resend", {"code": self.code, "note": "wrong file"}),
                           ("/api/dump", {"text": "follow up", "parent_code": self.code})):
            status, out = get(path, post=body)
            self.assertEqual(status, 400, (path, out))
            self.assertRegex(out["error"], r"names more than one card", path)
            self.assertEqual(self.state(), before, path)
        status, out = get("/api/dump", post={"text": "follow up", "parent_code": self.code, "owner": "ops"})
        self.assertEqual((status, [r["owner"] for r in out["routes"]]), (200, ["ops"]), out)
        self.assertEqual(get(f"/api/item/{self.code}"), (409, {"error": "ambiguous code"}), "Detail's read keeps its 409")


class RoundFiveFixture(RoundFourFixture):
    """D422 round 5: the exact owner is the only key, end to end. An owner is never lowercased, and a code is never
    used bare, anywhere after resolve_item_row: `Ops` is a retired workspace beside today's `ops`."""

    def setUp(self) -> None:
        super().setUp()
        self.assertNotIn("Ops", desk_d.OWNERS)

    def meta(self, key, value="1"):
        self.d.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, value))
        self.d.conn.commit()

    def state(self):
        rows = [tuple(r) for r in self.d.conn.execute(
            "SELECT code, owner, status, decision_id, reply_text, snoozed_until, parent_code FROM items ORDER BY id")]
        meta = [tuple(r) for r in self.d.conn.execute("SELECT key FROM meta WHERE key NOT LIKE 'code_seq:%' ORDER BY key")]
        return rows, meta, self.d.conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0]

    def archived_twins(self):
        """One archived card in today's `ops` and one in the retired `Ops`, sharing a code. Returns the code."""
        code = self.card(owner="ops", subject="ops root", reply="steer: go", at=ago(minutes=50))
        self.twin(self.card(owner="ops", subject="Ops root", reply="steer: go", at=ago(minutes=40)), code, owner="Ops")
        return code


class RetiredOwnerWriteTests(RoundFiveFixture):
    """Finding 1, and its class: a write for a row whose owner is not exactly a workspace of today's config is refused
    before anything is routed. It is never handed to the workspace its id folds to."""

    def test_a_follow_up_on_the_retired_twin_is_refused_not_routed_to_ops(self) -> None:
        code = self.archived_twins()
        before = self.state()
        # On af3e185 resolve_dump_parent lowercased the owner: Herdr's Follow-up on the closed `Ops` card was routed
        # to `ops`, under ops's card.
        with self.assertRaisesRegex(ValueError, "does not belong to the selected team"):
            self.app.submit_dump("follow up for Ops", owner="Ops", parent_code=code)
        get = serve(self, self.td.name, self.app)
        status, out = get("/api/dump", post={"text": "follow up for Ops", "parent_code": code, "owner": "Ops"})
        self.assertEqual((status, out.get("routes")), (400, None), out)
        for owner in ("OPS", " ops", "ops ", "o", 7):
            with self.subTest(owner=owner):
                self.assertEqual(get("/api/dump", post={"text": "follow up", "parent_code": code, "owner": owner})[0], 400)
        self.assertEqual(self.state(), before, "nothing was written or queued for either workspace")
        # Today's `ops` still takes a follow-up on its own card, by its exact id.
        res = self.app.submit_dump("follow up for ops", owner="ops", parent_code=code)
        self.assertEqual([(r["action"], r["owner"]) for r in res["routes"]], [("route", "ops")], res)

    def test_one_idempotency_key_never_replays_across_owners_that_differ_in_case(self) -> None:
        code = self.archived_twins()
        key = "d422-r5-idem-0001"
        first = self.app.submit_dump("follow up", owner="ops", parent_code=code, idempotency_key=key)
        self.assertEqual(first["routes"][0]["owner"], "ops")
        # On af3e185 the request hash lowercased the owner: the `Ops` request was answered with ops's stored result.
        with self.assertRaises(desk_d.IdempotencyConflictError):
            self.app.submit_dump("follow up", owner="Ops", parent_code=code, idempotency_key=key)

    def test_a_retired_owners_card_is_refused_with_or_without_the_selector(self) -> None:
        old = self.card(owner="product", subject="retired root", reply="steer: go", at=ago(hours=5))
        self.d.conn.execute("UPDATE items SET owner = 'retired-2024' WHERE code = ?", (old,))
        self.d.conn.commit()
        before = self.state()
        for owner in (None, "retired-2024", "product"):
            with self.subTest(owner=owner), self.assertRaisesRegex(ValueError, "does not belong to the selected team"):
                self.app.submit_dump("follow up", owner=owner, parent_code=old)
        self.assertEqual(self.state(), before)

    def test_no_write_on_a_retired_owners_open_card_is_routed(self) -> None:
        # One code, one row: nothing is ambiguous here. The row's owner is `Ops`, and its stored target is the
        # orchestrator of today's `ops`. On af3e185 a decision, a typed reply and a nudge were queued for that agent.
        open_code = self.open_card("ops", "Retired open card", kind="question")
        waiting = self.card(owner="ops", subject="Retired waiting card", reply="steer: go", at=ago(minutes=9))
        self.d.conn.execute("UPDATE items SET owner = 'Ops' WHERE code IN (?, ?)", (open_code, waiting))
        self.d.conn.commit()
        before = self.state()
        for name, write in (("decide", lambda: self.d.decide_item(open_code, "approve")),
                            ("nudge", lambda: self.d.nudge_waiting_item(waiting)),
                            ("fix and resend", lambda: self.d.flag_fix_resend(waiting, "wrong file")),
                            ("catch up", lambda: self.d.request_workspace_catchup("Ops")),
                            ("catch up via the app", lambda: self.app.request_workspace_catchup("Ops"))):
            with self.subTest(write=name), self.assertRaises(ValueError):
                write()
            self.assertEqual(self.state(), before, f"{name}: nothing was written or queued")
            self.assertFalse(self.d.conn.in_transaction, name)
        # Typed text never answers it either: the line is routed as text, the card stays open.
        self.d.ingest_inbound(rowid=9201, text=f"{open_code} yes")
        self.assertEqual(self.d.conn.execute("SELECT status, reply_text FROM items WHERE code = ?", (open_code,)).fetchone()[:],
                         ("open", None))
        self.assertEqual(self.d.conn.execute("SELECT COUNT(*) FROM deliveries WHERE owner = 'Ops'").fetchone()[0], 0)
        # The live workspace is untouched by all of this: its own catch-up still goes out.
        self.assertTrue(self.d.request_workspace_catchup("ops")["ok"])

    def test_a_route_or_a_filter_names_a_workspace_exactly_as_configured(self) -> None:
        # The classifier is handed today's ids. On af3e185 its answer was lowercased, so `Ops` was routed to `ops`.
        for owner in ("Ops", "OPS", " ops", None, 7):
            self.assertIsNone(desk_d.router_route_owner({"owner": owner}), owner)
        self.assertEqual(desk_d.router_route_owner({"owner": "ops"}), "ops")
        self.d.brain_dump_router = lambda payload: [{"action": "route", "owner": "Ops", "text": payload["text"]}]
        res = self.d.ingest_inbound(rowid=9202, text="please look at the deploy")
        self.assertEqual((res["status"], res["routes"]), ("needs_clarify", []), "the operator is asked; nothing is routed")
        self.assertEqual(self.d.conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0], 0)
        # The selector on a new dump, and the flat feed's filter: exact too.
        import deck_attachments
        self.assertIsNone(deck_attachments.resolve_explicit_attachment_owner("x", explicit_owner="Ops"))
        self.assertEqual(deck_attachments.resolve_explicit_attachment_owner("x", explicit_owner="ops"), "ops")
        self.archived_twins()
        for owner in ("Ops", "OPS", " ops"):
            with self.subTest(flat=owner), self.assertRaisesRegex(ValueError, "unknown owner"):
                deck_views.query_recent_activity(self.d, tz_name="UTC", owner=owner)
        self.assertEqual({r["owner"] for r in deck_views.query_recent_activity(self.d, tz_name="UTC", owner="ops")["items"]}, {"ops"})
        # What a typed prefix may still do: address a workspace of today's config, however the phone capitalised it.
        self.assertEqual((desk_d.dump_prefix_owner("Ops: check the deploy"), desk_d.dump_prefix_owner("Ops2024: x")), ("ops", None))

    def test_a_rows_provenance_is_read_under_its_own_owner_only(self) -> None:
        # On af3e185 the routine and skill links lowercased the row's owner: a retired `Ops` card linked into `ops`.
        for owner, ref in (("ops", {"owner": "ops", "id": "nightly"}), ("Ops", None)):
            out = deck_views.clean_routine_meta({"owner": owner, "routine_id": "nightly"}, {})
            self.assertEqual(out.get("routine_ref"), ref, owner)
        stored = json.dumps({"owner": "ops", "id": "catch-up", "label": "catch-up"})
        self.assertEqual(deck_views.parse_item_skill_ref(stored, expected_owner="ops")["owner"], "ops")
        self.assertIsNone(deck_views.parse_item_skill_ref(stored, expected_owner="Ops"))


class SharedCodeParkingTests(RoundFiveFixture):
    """Finding 2: the Deck, Later and Detail read parked_action:<CODE> through one rule. A code two rows share parks
    neither, so a card is in exactly one of Deck and Later and its Detail agrees."""

    def test_one_parked_key_never_moves_both_twins_to_later(self) -> None:
        code = self.open_card("ops", "ops action")
        solo = self.open_card("personal", "Solo action")
        for c in (code, solo):
            self.assertTrue(self.d.park_action_item(c, True)["parked"])  # parked while each code named one card
        self.twin(self.open_card("ops", "Ops action"), code, owner="Ops")  # then a legacy import brings a twin
        twins = {("ops", code), ("Ops", code)}

        def keys(rows):
            return {(r["owner"], r["code"].upper()) for r in rows}

        # On af3e185 the one key took both twins off the Deck and listed both in Later, while both Details said unparked.
        self.assertEqual(keys(self.d.open_items()) & twins, twins, "both twins stay on the Deck")
        self.assertEqual(keys(self.d.parked_action_items()), {("personal", solo)}, "Later holds the card of one code only")
        for owner in ("ops", "Ops"):
            self.assertEqual(keys(self.d.parked_action_items(owner)), set(), owner)
            self.assertEqual(keys(self.d.open_items(owner)), {(owner, code)}, owner)
            self.assertFalse(self.app.get_item(code, owner=owner)["parked"], f"{owner}: Detail agrees with the Deck")
        state = self.app.get_state()
        self.assertEqual(keys(state["items"]) & twins, twins)
        self.assertEqual(keys(state["parked_actions"]), {("personal", solo)})
        self.assertTrue(self.app.get_item(solo)["parked"])
        self.assertNotIn(("personal", solo), keys(self.d.open_items()))
        # The same rule in every other reader of the key: the stale-queue count and the CLI's two listings.
        stale = {(i["owner"], i["code"].upper()): i["parked"] for i in
                 desk_d.stale_queue_stats(self.d.conn, days=1, now_ts=(NOW + dt.timedelta(days=9)).timestamp())["items"]}
        self.assertEqual({k: stale[k] for k in twins | {("personal", solo)}},
                         {("ops", code): False, ("Ops", code): False, ("personal", solo): True})
        import steer_cli
        db = Path(self.td.name) / "desk.db"
        listed = {(c["owner"], c["code"].upper()): bool(c.get("parked")) for c in steer_cli.query_operator_db_cards(db_path=db)}
        self.assertEqual({k: listed[k] for k in twins | {("personal", solo)}},
                         {("ops", code): False, ("Ops", code): False, ("personal", solo): True})
        acts = {(a["owner"], a["code"].upper()): bool(a.get("parked")) for a in steer_cli.query_operator_db_actions(db_path=db)}
        self.assertEqual({k: acts[k] for k in twins | {("personal", solo)}},
                         {("ops", code): False, ("Ops", code): False, ("personal", solo): True})
        # And parking a shared code is still refused, so the key is never written for one.
        with self.assertRaises(deck_pwa.AmbiguousCardCode):
            self.d.park_action_item(code, False)


class SharedCodeWorkingTests(RoundFiveFixture):
    """Finding 3: Working applies the shared-code rule inside its statement, before LIMIT 12 picks the rows. A key on
    a code two rows share decides nothing: not membership, not the cooldown, not the status."""

    def setUp(self) -> None:
        super().setUp()
        self.code = self.card(owner="product", subject="product waits", reply="steer: go", at=ago(minutes=30))
        self.twin(self.card(owner="ops", subject="Ops waits", reply="steer: go", at=ago(minutes=31)), self.code, owner="Ops")
        self.solo = self.card(owner="personal", subject="Solo waits", reply="steer: go", at=ago(minutes=20))
        self.twins = {("product", self.code), ("Ops", self.code)}

    def working(self, **kw):
        return {(w["owner"], w["code"].upper()): w for w in
                deck_views.load_waiting_items(self.d.conn, cutoff=ago(days=2), working_starts_provider=None, **kw)}

    def test_a_dismissed_or_closed_key_on_a_shared_code_removes_neither_twin(self) -> None:
        for prefix in ("dismissed_waiting:", "waiting_closed_by:"):
            with self.subTest(key=prefix):
                self.meta(prefix + self.code, "PS99")
                self.meta(prefix + self.solo, "PS99")
                rows = self.working()
                # On af3e185 the key dropped both twins from Working before the shared-code check ever ran.
                self.assertEqual(set(rows) & self.twins, self.twins, "both twins are still listed")
                self.assertNotIn(("personal", self.solo), rows, "a code of one card is closed by its key as before")
                self.d.conn.execute("DELETE FROM meta WHERE key LIKE ?", (prefix + "%",))
                self.d.conn.commit()

    def test_a_nudge_key_on_a_shared_code_cools_down_neither_twin(self) -> None:
        for c in (self.code, self.solo):
            self.meta(f"nudge_sent:{c}", ago(seconds=30))
        rows = self.working()
        # On af3e185 one nudge key put both twins in cooldown.
        self.assertEqual({k: rows[k]["nudge_cooldown_until"] for k in self.twins}, dict.fromkeys(self.twins))
        self.assertIsNotNone(rows[("personal", self.solo)]["nudge_cooldown_until"])

    def test_a_key_on_a_shared_code_takes_no_slot_before_the_limit(self) -> None:
        # Two notices that would be in Working only through a key on the code they share, newer than twelve cards
        # that are waiting for real.
        note = self.card(owner="product", subject="product note", reply="Acknowledged", kind="notice", at=ago(minutes=2))
        self.twin(self.card(owner="ops", subject="Ops note", reply="Acknowledged", kind="notice", at=ago(minutes=1)), note, owner="Ops")
        real = {("personal", self.card(owner="personal", subject=f"real {n}", reply="steer: go", at=ago(minutes=3, seconds=n)))
                for n in range(12)}
        for key, value in ((f"waiting_ack:{note}", json.dumps({"status": "on it", "at": ago(minutes=1), "done": False})),
                           (f"fix_resend:{note}", json.dumps({"decision_id": "0123456789abcdef"}))):
            with self.subTest(key=key):
                self.meta(key, value)
                # The owed list raised Working's default cap to 50; the slot rule is pinned at the cap it was found at.
                rows = self.working(limit=12)
                # On af3e185 both notices were selected by the key and pushed two real rows past LIMIT 12.
                self.assertEqual(set(rows), real, "the twelve real rows, and no row selected by a shared code's key")
                self.d.conn.execute("DELETE FROM meta WHERE key = ?", (key,))
                self.d.conn.commit()
        # A code of one card is selected by its own ack exactly as before.
        own = self.card(owner="personal", subject="own note", reply="Acknowledged", kind="notice", at=ago(seconds=20))
        self.meta(f"waiting_ack:{own}", json.dumps({"status": "on it", "at": ago(seconds=10), "done": False}))
        self.assertEqual(self.working()[("personal", own)]["waiting_ack"]["status"], "on it")


class TypedCodeClarificationTests(RoundFiveFixture):
    """Finding 4: a code two rows share names no card in typed text, open or folded."""

    def test_a_shared_code_is_never_quoted_back_as_the_folded_card(self) -> None:
        into = self.open_card("product", "Newer card", kind="question")
        code = self.card(owner="product", subject="product folded", reply=f"Folded into {into}", folded=into, at=ago(minutes=9))
        self.twin(self.card(owner="ops", subject="Ops archived", reply="steer: go", at=ago(minutes=8)), code, owner="Ops")
        only = self.card(owner="personal", subject="personal folded", reply=f"Folded into {into}", folded=into, at=ago(minutes=7))
        # On af3e185 the clarification named the first folded twin (Product's) for a line that could mean either card.
        res = self.d.ingest_inbound(rowid=9301, text=f"{code} yes")
        self.assertNotEqual(res.get("route_method"), "folded_card_superseded", res)
        self.assertNotIn("superseded", res)
        stored = self.d.conn.execute("SELECT route_method, route_json FROM inbound WHERE rowid = 9301").fetchone()
        self.assertNotEqual(stored["route_method"], "folded_card_superseded")
        self.assertNotIn(f'"old_code": "{code}"', stored["route_json"] or "")
        # A folded card whose code is its own still gets the clarification, naming exactly that card.
        res = self.d.ingest_inbound(rowid=9302, text=f"{only} yes")
        self.assertEqual((res["route_method"], res["superseded"]),
                         ("folded_card_superseded", [{"old_code": only, "into_code": into, "owner": "personal"}]))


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
        ack = {"status": "Promoted to production", "done": True}
        self.assertEqual(self.out({"reply_text": "Acknowledged", "kind": "notice"}, ack), {"type": "read", "text": "Promoted to production"})
        self.assertEqual(self.out({"reply_text": "Acknowledged", "kind": "notice"}), {"type": "read", "text": ""})
        self.assertEqual(self.out({"reply_text": "steer: do it", "resolved_at": ago(hours=3)}, ack), {"type": "done", "text": "Promoted to production"})
        self.assertEqual(self.out({"reply_text": "A: Go"}, ack)["status"], "Promoted to production")
        self.assertEqual(self.out({"reply_text": "Done"}), {"type": "done", "text": ""})

    def test_progress_and_completion_for_dumps_replies_and_actions(self) -> None:
        action = {"kind": "action", "reply_text": "Done"}
        self.assertEqual(self.out(action), {"type": "done", "text": ""})
        for row in ({"kind": "dump"}, {"kind": "question", "reply_text": "steer: go"}, action):
            with self.subTest(row=row):
                for flags in ({"done": False}, {}):
                    self.assertEqual(self.out(row, {"status": "Checking", **flags}), {"type": "working", "text": "Checking"})
                self.assertEqual(self.out(row, {"status": "Verified", "done": True}), {"type": "done", "text": "Verified"})
        self.assertEqual(self.out({"reply_text": "A: Go"}, {"status": "Checking", "done": False}),
                         {"type": "chose", "letter": "A", "text": "Go", "status": "Checking"})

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
            self.ack(c, f"status {c}", done=c == codes[2])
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
        for page in (out, flat):
            types = {it["code"]: it["outcome"]["type"] for it in page["items"]}
            self.assertEqual(types[codes[0]], "working")
            self.assertEqual(types[codes[1]], "waiting")
            self.assertEqual(types[codes[2]], "done")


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
        self.ack(self.u_code, "Unique status shipped", done=True)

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
