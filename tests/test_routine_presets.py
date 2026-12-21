#!/usr/bin/env python3
"""D279 Steer preset routines: the allowlisted registry, 0-token read-only preflights (exit 10 when quiet),
meta['routine_presets'] persistence, GET/PUT /api/routine-presets, /api/system, and the Routine Inspector
reading each bundled SKILL.md through the O_NOFOLLOW reader."""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_pwa
import demo_mode
import desk_d
import steer_config
import steer_presets
import webpush

TOKEN = "tok-d279-routine-presets-0123456789abcdef"
LA = "America/Los_Angeles"


def iso_days_ago(days: float) -> str:
    return desk_d.iso_utc(dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days))


def write_deck(path: Path, cards: int = 12, updated_days_ago: float = 1.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    deck = {
        "schema": "balance-deck.v1",
        "pillar": "family",
        "updated_at": iso_days_ago(updated_days_ago),
        "cards": [{"id": f"c-{n:02d}", "text": f"Step outside for ten minutes ({n}).", "author": "House note"}
                  for n in range(cards)],
    }
    path.write_text(json.dumps(deck), encoding="utf-8")
    os.chmod(path, 0o600)


class RegistryTests(unittest.TestCase):
    def test_exact_presets_and_slots_in_display_order(self) -> None:
        self.assertEqual(steer_presets.PRESET_IDS, ("balance-deck-curate", "evenings-back", "stale-queue-sweep", "curate-reading-mix", "patch-check", "product-council", "agent-blocked", "host-pressure", "release-updates", "agent-currency", "off-host-watchdog"))
        self.assertEqual(steer_presets.SLOT_IDS, ("sun_1730", "sun_1800", "sun_1900", "mon_0800", "fri_1700", "sat_1000"))
        self.assertEqual([(s["cron"], s["label"]) for s in steer_presets.PRESET_SLOTS], [
            ("30 17 * * 0", "Sun 5:30 PM"), ("0 18 * * 0", "Sun 6:00 PM"), ("0 19 * * 0", "Sun 7:00 PM"),
            ("0 8 * * 1", "Mon 8:00 AM"), ("0 17 * * 5", "Fri 5:00 PM"), ("0 10 * * 6", "Sat 10:00 AM"),
        ])
        spec = steer_presets.SPECS_BY_ID
        self.assertEqual((spec["balance-deck-curate"]["title"], spec["balance-deck-curate"]["subtitle"]),
                         ("Refresh balance cards based on feedback", "Refreshes homescreen cards from your votes"))
        self.assertEqual((spec["evenings-back"]["title"], spec["evenings-back"]["subtitle"]),
                         ("Audit pushes that interrupted your evening", "Audits phone pushes after quiet hours"))
        self.assertEqual((spec["stale-queue-sweep"]["title"], spec["stale-queue-sweep"]["subtitle"]),
                         ("Bundle cards untouched for a week", "Bundles items untouched 7+ days for cleanup"))
        self.assertEqual([(s["default_enabled"], s["default_slot"], s["skill"]) for s in steer_presets.WEEKLY_SPECS], [
            (True, "sun_1800", "balance-deck-curate"), (True, "sun_1730", "evenings-back"), (False, "mon_0800", "stale-queue-sweep"), (False, "sun_1900", "curate-reading-mix"), (False, "mon_0800", "patch-check"),
            (False, "sun_1900", "product-council"),
        ])
        self.assertEqual([s["preflight"] for s in steer_presets.WEEKLY_SPECS], [
            ("balance-deck-stats", "--preflight"),
            ("evening-stats", "--days", "7", "--preflight"),
            ("stale-queue-stats", "--days", "7", "--preflight"),
            ("reading-mix", "--preflight"),
            ("host-updates", "--json"),
            ("product-council-stats", "--days", "7", "--preflight"),
        ])
        self.assertEqual(steer_presets.ROUTINE_PRESETS_META_KEY, "routine_presets")

    def test_resolve_fails_closed_on_malformed_values_and_drops_unknown_ids(self) -> None:
        defaults = steer_presets.resolve_routine_presets(None)
        self.assertEqual(defaults["stale-queue-sweep"], {"enabled": False, "slot": "mon_0800", "updated_at": None})
        self.assertEqual(defaults["evenings-back"]["enabled"], True)
        # Corrupt top-level JSON/type fails closed (all disabled, safe default slots, never raises).
        for bad_top in ("{not json", "[]", "null", "7"):
            bad_resolved = steer_presets.resolve_routine_presets(bad_top)
            self.assertEqual({k: v["enabled"] for k, v in bad_resolved.items()},
                             {k: False for k in steer_presets.PRESET_IDS})
        # Malformed entries (unhashable slot=[]/{}, string enabled="false", int enabled=1, non-dict entry)
        # fail closed without TypeError; absent preset keeps its default.
        got = steer_presets.resolve_routine_presets(json.dumps({
            "evenings-back": {"enabled": "false", "slot": ["sun_1730"], "updated_at": "2026-12-01T00:00:00Z"},
            "balance-deck-curate": {"enabled": True, "slot": {"bad": 1}},
            "stale-queue-sweep": ["not", "a", "dict"],
            "rm-rf": {"enabled": True, "slot": "sun_1730"},
        }))
        self.assertEqual(set(got), set(steer_presets.PRESET_IDS))
        self.assertEqual(got["evenings-back"], {"enabled": False, "slot": "sun_1730", "updated_at": "2026-12-01T00:00:00Z"})
        self.assertEqual(got["balance-deck-curate"]["enabled"], False)
        self.assertEqual(got["balance-deck-curate"]["slot"], "sun_1800")
        self.assertEqual(got["stale-queue-sweep"]["enabled"], False)
        # Absent entry keeps shipped default while valid sibling persists.
        partial = steer_presets.resolve_routine_presets(json.dumps({
            "stale-queue-sweep": {"enabled": True, "slot": "fri_1700"},
        }))
        self.assertEqual(partial["balance-deck-curate"]["enabled"], True)
        self.assertEqual(partial["evenings-back"]["enabled"], True)
        self.assertEqual((partial["stale-queue-sweep"]["enabled"], partial["stale-queue-sweep"]["slot"]), (True, "fri_1700"))

    def test_corrupt_stored_slot_list_still_allows_read_and_authenticated_repair(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            d = desk_d.DeskDaemon(Path(td) / "desk.db")
            try:
                d.conn.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                    (steer_presets.ROUTINE_PRESETS_META_KEY, json.dumps({
                        "evenings-back": {"enabled": True, "slot": []},
                        "balance-deck-curate": {"enabled": "false", "slot": "sun_1800"},
                    })),
                )
                d.conn.commit()
                got = d.get_routine_presets()
                self.assertFalse(got["evenings-back"]["enabled"])
                self.assertEqual(got["evenings-back"]["slot"], "sun_1730")
                self.assertFalse(got["balance-deck-curate"]["enabled"])
                # Authenticated PUT repair succeeds cleanly without TypeError.
                repaired = d.set_routine_preset("evenings-back", {"enabled": True, "slot": "sun_1900"})
                self.assertEqual((repaired["enabled"], repaired["slot"]), (True, "sun_1900"))
                after = d.get_routine_presets()
                self.assertEqual((after["evenings-back"]["enabled"], after["evenings-back"]["slot"]), (True, "sun_1900"))
            finally:
                d.close()

    def test_patch_validation_is_strict(self) -> None:
        ok = steer_presets.validate_preset_patch
        self.assertEqual(ok("evenings-back", {"enabled": False}), {"enabled": False})
        self.assertEqual(ok("evenings-back", {"slot": "sat_1000", "enabled": True}), {"slot": "sat_1000", "enabled": True})
        bad = [
            ("nope", {"enabled": True}), ("../evenings-back", {"enabled": True}), (None, {"enabled": True}),
            ("evenings-back", {}), ("evenings-back", []), ("evenings-back", "enabled"),
            ("evenings-back", {"enabled": "true"}), ("evenings-back", {"enabled": 1}),
            ("evenings-back", {"slot": "0 18 * * 0"}), ("evenings-back", {"slot": "sun_0300"}), ("evenings-back", {"slot": None}),
            ("evenings-back", {"cron": "* * * * *"}), ("evenings-back", {"enabled": True, "command": "rm -rf /"}),
            ("evenings-back", {"skill": "other"}), ("evenings-back", {"prompt": "x"}), ("evenings-back", {"path": "/etc"}),
        ]
        for pid, patch in bad:
            with self.assertRaises(ValueError, msg=f"{pid!r} {patch!r}"):
                ok(pid, patch)

    def test_next_slot_run_is_the_next_local_weekly_occurrence(self) -> None:
        # Tue 2026-12-08 09:00 PST -> Sun 2026-12-13 18:00 PST = 02:00Z Monday.
        now = dt.datetime(2026, 12, 8, 17, 0, tzinfo=dt.timezone.utc).timestamp()
        self.assertEqual(steer_presets.next_slot_run("sun_1800", LA, now), "2026-12-14T02:00:00Z")
        self.assertEqual(steer_presets.next_slot_run("mon_0800", LA, now), "2026-12-14T16:00:00Z")
        # Exactly at the slot rolls to next week.
        at = dt.datetime(2026, 12, 14, 2, 0, tzinfo=dt.timezone.utc).timestamp()
        self.assertEqual(steer_presets.next_slot_run("sun_1800", LA, at), "2026-12-21T02:00:00Z")


class StatsBase(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name)
        self.db = self.root / "desk.db"
        self.deck = self.root / "balance-deck" / "deck.json"
        self.d = desk_d.DeskDaemon(db_path=self.db, transport=deck_pwa._DemoTransport())
        self.addCleanup(self.d.close)

    def cli(self, *args: str) -> tuple:
        proc = subprocess.run([sys.executable, str(ROOT / "desk_d.py"), "--db", str(self.db), *args],
                              capture_output=True, text=True, timeout=30, cwd=str(ROOT))
        return proc.returncode, (json.loads(proc.stdout) if proc.stdout.strip() else None)

    def vote(self, card: str, vote: str, days_ago: float) -> None:
        self.d.conn.execute(
            "INSERT INTO balance_votes(card_id, vote, reason, note, pillar, created_at) VALUES (?, ?, '', '', 'family', ?)",
            (card, vote, iso_days_ago(days_ago)),
        )
        self.d.conn.commit()

    def card(self, *, kind: str = "question", touched_days_ago: float = 0.0, **kw) -> str:
        code = self.d.create_item(owner="product", body="Body", subject="Old thing", kind=kind,
                                  options=[{"key": "A", "label": "Yes"}] if kind == "question" else None, **kw)["code"]
        ts = iso_days_ago(touched_days_ago)
        self.d.conn.execute("UPDATE items SET created_at = ?, updated_at = ? WHERE code = ?", (ts, ts, code))
        self.d.conn.commit()
        return code


class BalanceDeckStatsTests(StatsBase):
    def test_quiet_only_with_no_votes_a_full_deck_and_a_fresh_file(self) -> None:
        write_deck(self.deck, cards=12, updated_days_ago=3)
        rc, out = self.cli("balance-deck-stats", "--preflight")
        self.assertEqual(rc, 10)
        self.assertEqual((out["votes_7d"], out["visible_cards"], out["deck_age_days"], out["needs_curate"]), (0, 12, 3, False))
        self.assertEqual(self.cli("balance-deck-stats")[0], 0, "without --preflight the exit is always 0")

    def test_votes_in_window_by_created_at_trigger_curation(self) -> None:
        write_deck(self.deck, cards=14, updated_days_ago=3)
        self.vote("c-01", "up", 9)  # outside the 7-day window (created_at), so still quiet
        self.assertEqual(self.cli("balance-deck-stats", "--preflight")[0], 10)
        self.vote("c-02", "up", 2)
        self.vote("c-03", "down", 1)
        self.vote("c-03", "down", 1)
        rc, out = self.cli("balance-deck-stats", "--days", "7", "--preflight")
        self.assertEqual(rc, 0)
        self.assertEqual((out["votes_7d"], out["up_7d"], out["down_7d"], out["hidden_7d"], out["hidden_total"]), (3, 1, 2, 1, 1))
        self.assertEqual((out["total_cards"], out["visible_cards"], out["needs_curate"]), (14, 13, True))

    def test_small_old_or_missing_deck_needs_curation(self) -> None:
        self.assertEqual(self.cli("balance-deck-stats", "--preflight")[0], 0, "no deck file counts as stale")
        write_deck(self.deck, cards=11)
        self.assertEqual(self.cli("balance-deck-stats", "--preflight")[0], 0)
        write_deck(self.deck, cards=12, updated_days_ago=31)
        rc, out = self.cli("balance-deck-stats", "--preflight")
        self.assertEqual((rc, out["deck_age_days"]), (0, 31))
        write_deck(self.deck, cards=13)
        self.vote("c-00", "down", 20)  # an old hide still lowers the visible count
        self.vote("c-01", "down", 20)
        rc, out = self.cli("balance-deck-stats", "--preflight")
        self.assertEqual((rc, out["visible_cards"]), (0, 11))

    def test_cli_is_strictly_read_only(self) -> None:
        write_deck(self.deck)
        self.d.close()
        before = self.db.read_bytes()
        for args in (("balance-deck-stats", "--preflight"), ("evening-stats", "--days", "7", "--preflight"),
                     ("stale-queue-stats", "--days", "7", "--preflight")):
            self.assertEqual(self.cli(*args)[0], 10, args)
        self.assertEqual(self.db.read_bytes(), before)
        self.d = desk_d.DeskDaemon(db_path=self.db)
        self.assertEqual(self.cli("balance-deck-stats", "--days", "0")[0], 2)
        missing = subprocess.run([sys.executable, str(ROOT / "desk_d.py"), "--db", str(self.root / "nope.db"), "stale-queue-stats"],
                                 capture_output=True, text=True, timeout=30)
        self.assertEqual(missing.returncode, 1)
        self.assertFalse((self.root / "nope.db").exists())


class EveningPreflightTests(StatsBase):
    def test_exit_10_when_no_evening_push_rang_and_0_when_one_did(self) -> None:
        self.d.set_fyi_quiet_hours({"timezone": LA})
        webpush.ensure_push_table(self.d.conn)
        rc, out = self.cli("evening-stats", "--days", "7", "--preflight")
        self.assertEqual((rc, out["evening_pushes"]), (10, 0))
        code = self.card()
        tz = dt.timezone(dt.timedelta(hours=-8))
        evening = (dt.datetime.now(tz) - dt.timedelta(days=1)).replace(hour=20, minute=15, second=0, microsecond=0).timestamp()
        self.d.conn.execute(
            "INSERT INTO push_deliveries(event_key, code, endpoint, title, body, state, created_at, pushed_at)"
            " VALUES (?, ?, 'https://push.example/phone', 't', 'b', 'pushed', ?, ?)",
            (f"{code}:new", code, evening, evening),
        )
        self.d.conn.commit()
        rc, out = self.cli("evening-stats", "--days", "7", "--preflight")
        self.assertEqual((rc, out["evening_pushes"]), (0, 1))
        self.assertEqual(self.cli("evening-stats", "--days", "7")[0], 0)


class StaleQueueStatsTests(StatsBase):
    def ledger_since(self, days_ago: float) -> None:
        """When the owed ledger began (meta['owed_since']); a fresh database starts it at creation."""
        self.d.conn.execute("UPDATE meta SET value = ? WHERE key = 'owed_since'", (iso_days_ago(days_ago),))
        self.d.conn.commit()

    def resolve(self, code: str, days_ago: float, *, reply: str = "", ack_at: float = None, status: str = "answered") -> None:
        self.d.conn.execute("UPDATE items SET status = ?, resolved_at = ?, reply_text = ? WHERE code = ?",
                            (status, iso_days_ago(days_ago), reply or None, code))
        if ack_at is not None:
            self.d.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (
                f"waiting_ack:{code}", json.dumps({"status": "on it", "at": iso_days_ago(ack_at), "done": False})))
        self.d.conn.commit()

    def working(self) -> set:
        import deck_views
        cutoff = desk_d.iso_utc(dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=6))
        return {(w["owner"], w["code"]) for w in
                deck_views.load_waiting_items(self.d.conn, cutoff=cutoff, working_starts_provider=None, limit=500)}

    def stale_waiting(self, out: dict) -> set:
        return {(i["owner"], i["code"]) for i in out["items"] if i["state"] == "waiting"}

    def test_counts_open_snoozed_and_waiting_items_untouched_for_days(self) -> None:
        self.ledger_since(30)
        self.card(touched_days_ago=1)
        self.assertEqual(self.cli("stale-queue-stats", "--days", "7", "--preflight")[0], 10)
        old_q = self.card(touched_days_ago=9)
        old_notice = self.card(kind="notice", touched_days_ago=8)
        snoozed = self.card(touched_days_ago=10)
        self.d.conn.execute("UPDATE items SET snoozed_until = ? WHERE code = ?",
                            (desk_d.iso_utc(dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=2)), snoozed))
        self.d.conn.commit()
        alert = self.card(touched_days_ago=12)
        self.d.conn.execute("UPDATE items SET alert_key = 'disk:root' WHERE code = ?", (alert,))
        self.d.conn.commit()
        waiting = self.card(touched_days_ago=11)
        done = self.card(touched_days_ago=11)
        for code, is_done in ((waiting, False), (done, True)):
            self.d.conn.execute("UPDATE items SET status = 'answered', resolved_at = ? WHERE code = ?", (iso_days_ago(11), code))
            self.d.conn.execute("INSERT INTO meta(key, value) VALUES (?, ?)", (
                f"waiting_ack:{code}", json.dumps({"status": "on it", "at": iso_days_ago(10.5), "done": is_done}),
            ))
        self.d.conn.commit()
        rc, out = self.cli("stale-queue-stats", "--days", "7", "--preflight")
        self.assertEqual(rc, 0)
        self.assertEqual(out["stale_count"], 4)
        self.assertEqual(out["by_state"], {"open": 2, "snoozed": 1, "waiting": 1})
        self.assertEqual(out["by_workspace"], {"product": 4})
        self.assertEqual([i["code"] for i in out["items"]], [waiting, snoozed, old_q, old_notice], "oldest first")
        self.assertNotIn(alert, json.dumps(out), "living alerts stay with their watchers")
        self.assertEqual(out["items"][0]["age_days"], 10)
        self.assertEqual(desk_d.stale_queue_stats(self.d.conn, days=14)["stale_count"], 0)

    def test_stale_waiting_excludes_cards_taken_over_by_non_notice_child_or_topic(self) -> None:
        self.ledger_since(30)
        taken_child = self.card(touched_days_ago=11)
        taken_topic = self.card(touched_days_ago=11)
        notice_only = self.card(touched_days_ago=11)
        self.d.conn.execute("UPDATE items SET topic_key = 'tax:plan' WHERE code = ?", (taken_topic,))
        for code in (taken_child, taken_topic, notice_only):
            self.d.conn.execute(
                "UPDATE items SET status = 'delivered', resolved_at = ? WHERE code = ?",
                (iso_days_ago(11), code),
            )
            self.d.conn.execute(
                "INSERT INTO meta(key, value) VALUES (?, ?)",
                (f"waiting_ack:{code}", json.dumps({"status": "working", "at": iso_days_ago(10.5), "done": False})),
            )
        self.d.conn.commit()
        # Non-notice child supersedes taken_child; non-notice newer topic card supersedes taken_topic;
        # notice child does NOT supersede notice_only (matches Working / WAITING_TAKEOVER_SQL).
        c1 = self.card(touched_days_ago=10, kind="question")
        c2 = self.card(touched_days_ago=10, kind="question")
        c3 = self.card(touched_days_ago=10, kind="notice")
        self.d.conn.execute("UPDATE items SET parent_code = ?, status = 'delivered' WHERE code = ?", (taken_child, c1))
        self.d.conn.execute("UPDATE items SET topic_key = 'tax:plan', status = 'delivered' WHERE code = ?", (c2,))
        self.d.conn.execute("UPDATE items SET parent_code = ?, status = 'delivered' WHERE code = ?", (notice_only, c3))
        self.d.conn.commit()
        out = desk_d.stale_queue_stats(self.d.conn, days=7)
        codes = [i["code"] for i in out["items"]]
        self.assertNotIn(taken_child, codes)
        self.assertNotIn(taken_topic, codes)
        self.assertIn(notice_only, codes)
        self.assertEqual(self.stale_waiting(out), {("product", notice_only)})
        self.assertLessEqual(self.stale_waiting(out), self.working(), "Working applies the same takeover rule")

    def test_waiting_is_the_live_working_ledger_and_skips_rows_resolved_before_it_began(self) -> None:
        # The ledger began 10 days ago. A row an agent last acked 10.5 days ago but resolved before that is not owed:
        # Working and `steer owed` never list it, so the sweep must not offer it either.
        self.ledger_since(10)
        ghost = self.card(touched_days_ago=12)
        self.resolve(ghost, 11, ack_at=10.5)
        acked = self.card(touched_days_ago=9.5)
        self.resolve(acked, 9, ack_at=8.5)
        steered = self.card(touched_days_ago=9.5)  # owed by its steer: reply, with no ack at all
        self.resolve(steered, 9, reply="steer: ship it")
        dump = self.card(kind="dump", touched_days_ago=9.5)
        self.resolve(dump, 9, status="delivered")
        fresh = self.card(touched_days_ago=3)
        self.resolve(fresh, 2, reply="steer: go")
        acked_recently = self.card(touched_days_ago=9.5)
        self.resolve(acked_recently, 9, ack_at=1)
        closed = []
        for prefix in ("dismissed_waiting:", "waiting_closed_by:"):
            code = self.card(touched_days_ago=9.5)
            self.resolve(code, 9, reply="steer: go")
            self.d.conn.execute("INSERT INTO meta(key, value) VALUES (?, ?)", (prefix + code, "1"))
            self.d.conn.commit()
            closed.append(code)
        folded = self.card(touched_days_ago=9.5)
        self.resolve(folded, 9, reply="steer: go")
        self.d.conn.execute("UPDATE items SET folded_into = ? WHERE code = ?", (acked, folded))
        self.d.conn.commit()
        alert = self.card(touched_days_ago=9.5)  # owed in Working, but left to its incident watcher here
        self.resolve(alert, 9, reply="steer: go")
        self.d.conn.execute("UPDATE items SET alert_key = 'disk:root' WHERE code = ?", (alert,))
        self.d.conn.commit()
        garbled = self.card(touched_days_ago=9.2)  # an unreadable ack reads as no ack, as it does in Working
        self.resolve(garbled, 9, reply="steer: go")
        self.d.conn.execute("INSERT INTO meta(key, value) VALUES (?, 'not json')", (f"waiting_ack:{garbled}",))
        self.d.conn.commit()
        working = self.working()
        out = desk_d.stale_queue_stats(self.d.conn, days=7)
        self.assertEqual(self.stale_waiting(out),
                         {("product", acked), ("product", steered), ("product", dump), ("product", garbled)})
        self.assertLessEqual(self.stale_waiting(out), working, "every stale waiting row is one Working lists")
        self.assertNotIn(("product", ghost), working)
        self.assertEqual(working - self.stale_waiting(out),
                         {("product", fresh), ("product", acked_recently), ("product", alert)},
                         "Working rows touched inside the week, and living alerts, are not stale")
        self.assertEqual(out["by_state"]["waiting"], 4)
        self.assertEqual([(i["code"], i["age_days"]) for i in out["items"]],
                         [(steered, 9), (dump, 9), (garbled, 9), (acked, 8)],
                         "oldest first; an acked row is dated by the agent's last ack")
        rc, cli = self.cli("stale-queue-stats", "--days", "7", "--preflight")
        self.assertEqual((rc, self.stale_waiting(cli)), (0, self.stale_waiting(out)))
        # A database whose ledger began today lists none of these old rows as owed.
        self.ledger_since(0)
        self.assertEqual(self.stale_waiting(desk_d.stale_queue_stats(self.d.conn, days=7)), set())

    def test_a_code_two_rows_share_reads_its_ack_as_no_ack_like_working(self) -> None:
        self.ledger_since(30)
        a = self.card(touched_days_ago=9.5)
        b = self.card(touched_days_ago=9.5)
        for code in (a, b):
            self.resolve(code, 9, ack_at=8.5)
        dump = self.card(kind="dump", touched_days_ago=9.5)
        self.resolve(dump, 9, status="delivered")
        dump_twin = self.card(kind="dump", touched_days_ago=9.5)
        self.resolve(dump_twin, 9, status="delivered")
        # A legacy import: b and dump_twin now carry the codes of a and dump in another case.
        self.d.conn.execute("UPDATE items SET code = ?, owner = 'ops' WHERE code = ?", (a.lower(), b))
        self.d.conn.execute("UPDATE items SET code = ?, owner = 'ops' WHERE code = ?", (dump.lower(), dump_twin))
        self.d.conn.execute("INSERT INTO meta(key, value) VALUES (?, '1')", (f"dismissed_waiting:{dump}",))
        self.d.conn.commit()
        out = desk_d.stale_queue_stats(self.d.conn, days=7)
        # The shared ack owes neither question; the shared dismissal closes neither dump.
        self.assertEqual(self.stale_waiting(out), {("product", dump), ("ops", dump.lower())})
        self.assertEqual(self.stale_waiting(out), self.working())

    def test_only_saved_actions_left_is_quiet_for_preflight_runner_and_status(self) -> None:
        import preset_runner
        action = self.card(kind="action", touched_days_ago=9)
        self.d.conn.execute("INSERT INTO meta(key, value) VALUES (?, ?)", (f"parked_action:{action}", iso_days_ago(9)))
        self.d.conn.commit()
        now = dt.datetime.now(dt.timezone.utc).timestamp()

        def status() -> tuple:
            row = next(v for v in steer_presets.build_preset_views(self.d.conn, now_ts=now) if v["id"] == "stale-queue-sweep")
            return row["status_line"], row["would_skip"]

        rc, out = self.cli("stale-queue-stats", "--days", "7", "--preflight")
        self.assertEqual((rc, out["stale_count"], out["actionable_count"], out["parked_count"]), (10, 1, 0, 1))
        self.assertEqual([(i["code"], i["parked"]) for i in out["items"]], [(action, True)], "still listed, flagged")
        self.assertEqual(preset_runner.preflight("stale-queue-sweep", self.d.conn, self.db, now), 10)
        self.assertEqual(status(), ("Nothing to clear (1 saved action kept), so it would skip", True))
        self.card(touched_days_ago=8)
        rc, out = self.cli("stale-queue-stats", "--days", "7", "--preflight")
        self.assertEqual((rc, out["stale_count"], out["actionable_count"], out["parked_count"]), (0, 2, 1, 1))
        self.assertEqual(preset_runner.preflight("stale-queue-sweep", self.d.conn, self.db, now), 0)
        self.assertEqual(status(), ("1 item untouched 7+ days", False))
        self.assertEqual(self.cli("stale-queue-stats", "--days", "7")[0], 0, "without --preflight the exit is always 0")


class MetaPersistenceTests(StatsBase):
    def test_defaults_set_and_exact_meta_shape(self) -> None:
        self.assertEqual(self.d.get_routine_presets()["balance-deck-curate"],
                         {"enabled": True, "slot": "sun_1800", "updated_at": None})
        got = self.d.set_routine_preset("stale-queue-sweep", {"enabled": True, "slot": "fri_1700"})
        self.assertEqual((got["enabled"], got["slot"]), (True, "fri_1700"))
        raw = json.loads(self.d.conn.execute("SELECT value FROM meta WHERE key = 'routine_presets'").fetchone()[0])
        self.assertEqual(set(raw), set(steer_presets.PRESET_IDS))
        self.assertTrue(all(set(v) == {"enabled", "slot", "updated_at"} for v in raw.values()))
        self.assertEqual(raw["stale-queue-sweep"]["slot"], "fri_1700")
        self.assertRegex(raw["stale-queue-sweep"]["updated_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_rejections_write_nothing(self) -> None:
        for pid, patch in (("unknown", {"enabled": True}), ("evenings-back", {"slot": "30 17 * * 0"}),
                           ("evenings-back", {"enabled": True, "extra": 1}), ("evenings-back", {"enabled": "false"})):
            with self.assertRaises(ValueError):
                self.d.set_routine_preset(pid, patch)
        self.assertIsNone(self.d.conn.execute("SELECT value FROM meta WHERE key = 'routine_presets'").fetchone())
        self.assertFalse(self.d.conn.in_transaction)

    def test_idempotent_replay_and_conflict(self) -> None:
        self.d.set_routine_preset("evenings-back", {"enabled": False}, idempotency_key="idem-preset-01")
        self.d.set_routine_preset("evenings-back", {"enabled": True}, idempotency_key="idem-preset-02")
        replay = self.d.set_routine_preset("evenings-back", {"enabled": False}, idempotency_key="idem-preset-01")
        self.assertTrue(replay["enabled"], "a replayed key writes nothing")
        with self.assertRaises(desk_d.IdempotencyConflictError):
            self.d.set_routine_preset("evenings-back", {"slot": "sat_1000"}, idempotency_key="idem-preset-01")


class PresetViewsTests(StatsBase):
    def test_grounded_status_lines(self) -> None:
        self.d.set_fyi_quiet_hours({"timezone": LA, "start_hour": 21, "end_hour": 7})
        write_deck(self.deck, cards=12)
        views = {v["id"]: v for v in steer_presets.build_preset_views(self.d.conn, balance_deck_path=self.deck)}
        self.assertEqual(views["balance-deck-curate"]["status_line"], "Deck is fresh · skips quietly")
        self.assertEqual(views["evenings-back"]["status_line"], "Skips when no phone push rang after 9 PM",
                         "uses the operator's live quiet start hour")
        self.assertEqual(views["stale-queue-sweep"]["status_line"], "Nothing older than 7 days today, so it would skip")
        self.assertTrue(all(views[s["id"]]["would_skip"] is True for s in steer_presets.WEEKLY_SPECS if s["id"] not in ("curate-reading-mix", "patch-check")))
        for n in range(8):
            self.vote(f"c-{n:02d}", "up", 1)
        self.vote("c-10", "down", 1)
        self.vote("c-11", "down", 2)
        self.card(touched_days_ago=8)
        views = {v["id"]: v for v in steer_presets.build_preset_views(self.d.conn, balance_deck_path=self.deck)}
        self.assertEqual(views["balance-deck-curate"]["status_line"], "10 votes this week, 2 hidden · next run proposes 1 refresh")
        self.assertEqual(views["stale-queue-sweep"]["status_line"], "1 item untouched 7+ days")
        self.assertFalse(views["balance-deck-curate"]["would_skip"])
        v = views["stale-queue-sweep"]
        self.assertEqual((v["owner"], v["kind"], v["enabled"], v["status"], v["next_run_at"], v["timezone"]),
                         ("steer", "cli_skill", False, "disabled", None, LA))
        self.assertEqual((v["title"], v["slot"], v["slot_label"], v["schedule"]), ("Bundle cards untouched for a week", "mon_0800", "Mon 8:00 AM", "0 8 * * 1"))
        self.assertEqual(views["evenings-back"]["status"], "scheduled")
        self.assertIsNotNone(views["evenings-back"]["next_run_at"])

    def test_runtime_row_supplies_last_run_and_status(self) -> None:
        rows = [{"id": "evenings-back", "owner": "ops", "skill": "evenings-back", "status": "quiet",
                 "last_run_at": "2026-12-06T01:30:00Z"},
                {"id": "balance-deck-curate", "owner": "ops", "skill": "someone-else", "status": "error"}]
        views = {v["id"]: v for v in steer_presets.build_preset_views(self.d.conn, runtime_rows=rows)}
        self.assertEqual((views["evenings-back"]["status"], views["evenings-back"]["last_run_at"]), ("quiet", "2026-12-06T01:30:00Z"))
        self.assertEqual(views["balance-deck-curate"]["status"], "scheduled", "a different skill is not this preset")


class PresetHttpTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name)
        self.empty_skills = self.root / "skills"
        self.empty_skills.mkdir()
        self.app = deck_pwa.DeckApp(db_path=self.root / "desk.db", token=TOKEN, dry_run_deliveries=True,
                                    config=steer_config.load_steer_config(use_starter_only=True),
                                    skills_dir=self.empty_skills)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), deck_pwa.make_handler(self.app))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.port = srv.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self._n = 0

    def req(self, method: str, path: str, body=None, *, token: str = TOKEN, idem: str = "auto", headers=None):
        data = None if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode("utf-8"))
        hdrs = {"Authorization": f"Bearer {token}"} if token else {}
        if data is not None:
            hdrs["Content-Type"] = "application/json"
        if method == "PUT" and idem:
            self._n += 1
            hdrs["Idempotency-Key"] = f"idem-test-{self._n:04d}" if idem == "auto" else idem
        hdrs.update(headers or {})
        r = urllib.request.Request(self.base + path, data=data, headers=hdrs, method=method)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(r, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode("utf-8") or "{}")
            finally:
                exc.close()

    def test_get_requires_auth_and_is_lock_free(self) -> None:
        self.assertEqual(self.req("GET", "/api/routine-presets", token=""), (401, {"error": "unauthorized"}))
        with self.app.lock:  # a writer holding the app lock never blocks the read
            t0 = time.monotonic()
            status, body = self.req("GET", "/api/routine-presets")
            self.assertLess(time.monotonic() - t0, 2.0)
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual([p["id"] for p in body["presets"]], list(steer_presets.PRESET_IDS))
        self.assertEqual([s["id"] for s in body["slots"]], list(steer_presets.SLOT_IDS))
        blob = json.dumps(body)
        self.assertNotIn(str(self.root), blob)

    def test_put_auth_csrf_and_idempotency_key(self) -> None:
        path = "/api/routine-presets/evenings-back"
        self.assertEqual(self.req("PUT", path, {"enabled": False}, token="")[0], 401)
        cookie = {"Cookie": f"desk_token={TOKEN}", "Origin": "https://evil.example"}
        self.assertEqual(self.req("PUT", path, {"enabled": False}, token="", headers=cookie)[0], 403)
        no_origin = {"Cookie": f"desk_token={TOKEN}"}
        self.assertEqual(self.req("PUT", path, {"enabled": False}, token="", headers=no_origin)[0], 403,
                         "a cookie-only mutation needs a positive same-origin signal")
        same = {"Cookie": f"desk_token={TOKEN}", "Origin": self.base, "Sec-Fetch-Site": "same-origin"}
        self.assertEqual(self.req("PUT", path, {"enabled": False}, token="", headers=same)[0], 200)
        status, body = self.req("PUT", path, {"enabled": True}, idem="")
        self.assertEqual((status, body["error"]), (400, "Idempotency-Key header is required"))
        self.assertEqual(self.req("PUT", path, {"enabled": True}, idem="bad key!")[0], 400)

    def test_put_allowlist_rejections(self) -> None:
        self.assertEqual(self.req("PUT", "/api/routine-presets/rm-rf", {"enabled": True}), (404, {"error": "unknown preset"}))
        self.assertEqual(self.req("PUT", "/api/routine-presets/evenings-back/x", {"enabled": True})[0], 404)
        self.assertEqual(self.req("PUT", "/api/routine-presets/", {"enabled": True})[0], 404)
        for bad in ({"slot": "0 18 * * 0"}, {"slot": "tue_0300"}, {"enabled": "true"}, {"enabled": None}, {},
                    {"enabled": True, "cron": "* * * * *"}, {"command": "sh -c id"}, {"skill": "other"},
                    {"prompt": "do anything"}, {"slot": "sun_1730", "path": "/etc/passwd"}, ["enabled"], "enabled"):
            status, body = self.req("PUT", "/api/routine-presets/evenings-back", bad)
            self.assertEqual(status, 400, bad)
            self.assertIn("error", body)
        self.assertEqual(self.req("PUT", "/api/routine-presets/evenings-back", b"{nope")[0], 400)
        self.assertEqual(self.req("GET", "/api/routine-presets")[1]["presets"][1]["updated_at"], None, "nothing was written")

    def test_toggle_undo_round_trip_persists(self) -> None:
        path = "/api/routine-presets/stale-queue-sweep"
        status, body = self.req("PUT", path, {"enabled": True})
        self.assertEqual(status, 200)
        self.assertEqual((body["preset"]["id"], body["preset"]["enabled"], body["preset"]["slot"]), ("stale-queue-sweep", True, "mon_0800"))
        self.assertEqual(len(body["presets"]), 11)
        self.assertEqual(len(body["slots"]), 6)
        status, body = self.req("PUT", path, {"slot": "sat_1000"})
        self.assertEqual((body["preset"]["slot_label"], body["preset"]["schedule"]), ("Sat 10:00 AM", "0 10 * * 6"))
        status, body = self.req("PUT", path, {"enabled": False})  # Undo
        self.assertEqual((status, body["preset"]["enabled"], body["preset"]["status"]), (200, False, "disabled"))
        d = desk_d.DeskDaemon(db_path=self.root / "desk.db")
        try:
            self.assertEqual({k: v for k, v in d.get_routine_presets()["stale-queue-sweep"].items() if k != "updated_at"},
                             {"enabled": False, "slot": "sat_1000"})
        finally:
            d.close()

    def test_same_key_replays_and_conflicts(self) -> None:
        path = "/api/routine-presets/evenings-back"
        self.assertEqual(self.req("PUT", path, {"enabled": False}, idem="idem-same-0001")[0], 200)
        self.assertEqual(self.req("PUT", path, {"enabled": True}, idem="idem-other-002")[0], 200)
        status, body = self.req("PUT", path, {"enabled": False}, idem="idem-same-0001")
        self.assertEqual((status, body["preset"]["enabled"]), (200, True), "a retried request does not re-apply")
        self.assertEqual(self.req("PUT", path, {"slot": "sat_1000"}, idem="idem-same-0001")[0], 409)

    def test_busy_write_lock_fails_fast_with_503(self) -> None:
        with mock.patch.object(deck_pwa, "PRESET_WRITE_WAIT_SEC", 0.05), self.app.lock:
            t0 = time.monotonic()
            status, body = self.req("PUT", "/api/routine-presets/evenings-back", {"enabled": False})
            self.assertLess(time.monotonic() - t0, 2.0)
        self.assertEqual((status, body), (503, {"error": "busy, try again"}))

    def test_host_guard_toggle_and_watchdog_are_visible_over_http(self):
        status, body = self.req("PUT", "/api/routine-presets/host-pressure", {"enabled": True})
        self.assertEqual(status, 200)
        self.assertTrue(body["preset"]["enabled"])
        self.assertIn(body["preset"]["profile"], ("laptop", "workstation", "server"))
        status, detail = self.req("GET", "/api/routine/steer/host-pressure")
        self.assertEqual(status, 200)
        self.assertEqual(detail["kind"], "watch")
        self.assertIn("thresholds", detail)
        status, detail = self.req("GET", "/api/routine/steer/off-host-watchdog")
        self.assertEqual(status, 200)
        self.assertTrue(detail["read_only"])
        self.assertNotIn("url", detail)
        self.assertIn("configured", detail)
        self.assertEqual(self.req("PUT", "/api/routine-presets/off-host-watchdog", {"enabled": True})[0], 400)
        status, body = self.req("PUT", "/api/routine-presets/host-pressure", {"enabled": False})
        self.assertEqual(status, 200)
        self.assertFalse(body["preset"]["enabled"])

    def test_routine_inspector_reads_every_bundled_skill_with_o_nofollow(self) -> None:
        for pid in (s["id"] for s in steer_presets.WEEKLY_SPECS):
            status, body = self.req("GET", f"/api/routine/steer/{pid}")
            self.assertEqual(status, 200, pid)
            self.assertEqual((body["skill_status"], body["skill"], body["preset"], body["owner"]), ("ok", pid, True, "steer"))
            self.assertIn("preflight" if pid == "patch-check" else "--preflight", body["skill_markdown"])
            self.assertTrue(body["skill_description"])
            self.assertEqual(body["title"], steer_presets.SPECS_BY_ID[pid]["title"])
            self.assertNotIn(str(ROOT), json.dumps(body))
        self.assertEqual(self.req("GET", "/api/routine/steer/not-a-preset")[0], 404)
        self.assertEqual(self.req("GET", "/api/routine/steer/evenings-back", token="")[0], 401)

    def test_operator_skill_wins_and_a_symlinked_bundled_root_is_refused(self) -> None:
        (self.empty_skills / "evenings-back").mkdir()
        (self.empty_skills / "evenings-back" / "SKILL.md").write_text("---\ndescription: Mine\n---\n# My copy\n")
        self.assertEqual(self.req("GET", "/api/routine/steer/evenings-back")[1]["skill_markdown"], "# My copy")
        link = self.root / "bundled-link"
        os.symlink(steer_presets.BUNDLED_SKILLS_DIR, link)
        with mock.patch.object(steer_presets, "BUNDLED_SKILLS_DIR", link):
            body = self.req("GET", "/api/routine/steer/stale-queue-sweep")[1]
        self.assertEqual((body["skill_status"], body["skill_markdown"]), ("unavailable", None))

    def test_system_snapshot_carries_presets_and_hides_runner_duplicates(self) -> None:
        snap = {"routines": [
            {"id": "evenings-back", "owner": "ops", "skill": "evenings-back", "status": "quiet", "last_run_at": "2026-12-06T01:30:00Z"},
            {"id": "evenings-back", "owner": "app", "skill": "my-own-thing"},
            {"id": "nightly", "owner": "ops", "skill": "x"},
        ]}
        out = self.app.attach_routine_presets(snap)
        self.assertEqual([(r["id"], r["owner"]) for r in out["routines"]], [("evenings-back", "app"), ("nightly", "ops")])
        self.assertEqual(len(snap["routines"]), 3, "the cached snapshot is not mutated")
        self.assertEqual([p["id"] for p in out["routine_presets"]], list(steer_presets.PRESET_IDS))
        self.assertEqual(out["routine_presets"][1]["status"], "quiet")
        self.assertEqual([s["id"] for s in out["routine_preset_slots"]], list(steer_presets.SLOT_IDS))


class DemoPresetTests(unittest.TestCase):
    def test_demo_seeds_the_mockup_and_serves_presets_in_system(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db_path = root / "demo.db"
            demo_mode.seed_demo_workspace(db_path, root / "assets", root / "balance-deck" / "deck.json")
            app = deck_pwa.DeckApp(db_path=db_path, demo_mode=True, config=steer_config.load_steer_config(use_starter_only=True))
            srv = ThreadingHTTPServer(("127.0.0.1", 0), deck_pwa.make_handler(app))
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(f"http://127.0.0.1:{srv.server_address[1]}/api/system", timeout=10) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
            finally:
                srv.shutdown()
                srv.server_close()
            lines = [(p["title"], p["enabled"], p["slot_label"], p["status_line"]) for p in body["routine_presets"]]
            self.assertEqual(lines[0], ("Refresh balance cards based on feedback", True, "Sun 6:00 PM", "10 votes this week, 2 hidden · next run proposes 1 refresh"))
            self.assertEqual(lines[1][:3], ("Audit pushes that interrupted your evening", True, "Sun 5:30 PM"))
            self.assertTrue(lines[1][3].startswith("Skips when no phone push rang after "))
            self.assertEqual(lines[2], ("Bundle cards untouched for a week", False, "Mon 8:00 AM", "Nothing older than 7 days today, so it would skip"))
            self.assertEqual(len(body["routine_preset_slots"]), 6)
            for pid in (s["id"] for s in steer_presets.WEEKLY_SPECS):
                self.assertEqual(app.get_routine_detail("steer", pid)["skill_status"], "ok", pid)


class BundledSkillTests(unittest.TestCase):
    def test_three_portable_skills(self) -> None:
        for slug, preflight in (("balance-deck-curate", "balance-deck-stats"), ("evenings-back", "evening-stats"),
                                ("stale-queue-sweep", "stale-queue-stats"), ("product-council", "product-council-stats")):
            text = (ROOT / "skills" / slug / "SKILL.md").read_text(encoding="utf-8")
            self.assertTrue(text.startswith(f"---\nname: {slug}\n"), slug)
            self.assertIn(f"desk_d.py {preflight}", text)
            self.assertIn("--preflight", text)
            self.assertIn("exit 10", text)
            self.assertIn("mode=ro", text)
            self.assertNotIn("/tmp/", text, "scratch files live in a mktemp -d dir")
            self.assertNotRegex(text, r"/home/|/Users/|/root/")
        curate = (ROOT / "skills/balance-deck-curate/SKILL.md").read_text(encoding="utf-8")
        self.assertNotIn("voted_at", curate)
        self.assertIn("SELECT card_id, vote, reason, note, pillar, created_at", curate)
        self.assertIn('W=$(mktemp -d)', curate)
        self.assertIn("trap 'rm -rf \"$W\"' EXIT", curate)
        # The documented vote query runs against the real schema.
        with tempfile.TemporaryDirectory() as td:
            d = desk_d.DeskDaemon(db_path=Path(td) / "desk.db")
            try:
                d.conn.execute("SELECT card_id, vote, reason, note, pillar, created_at FROM balance_votes "
                               "ORDER BY created_at DESC LIMIT 200").fetchall()
            finally:
                d.close()
        sweep = (ROOT / "skills/stale-queue-sweep/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("Nothing changes until you tap A", sweep)
        self.assertIn("one card per run", sweep)
        for slug in ("evenings-back", "stale-queue-sweep", "product-council"):
            self.assertIn(slug, __import__("steer_setup").SHARED_RELEASE_SKILLS)
        council = (ROOT / "skills/product-council/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("zero cards", council)
        self.assertIn("stop and send nothing", council)
        self.assertIn("at most one card per run", council)


if __name__ == "__main__":
    unittest.main()
