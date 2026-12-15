#!/usr/bin/env python3
"""Teams: the five status words and the operator's one-line priority (server side).

A team is waiting on you, down, stalled, working or quiet, in that order, and unknown (None) when nothing
was observed. The priority is the operator's own line: only PUT /api/team/<owner>/priority writes it.
"""
from __future__ import annotations

import datetime as dt
import io
import json
import os
import queue
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import ExitStack, closing, redirect_stderr, redirect_stdout
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_pwa
import demo_mode
import desk_d
import focus_state
import inbox_sync
import steer_cli
import steer_config
import system_status

TOKEN = "tok-team-priority-0123456789abcdef"
NOW = 1_800_036_000.0  # mid-morning Pacific, clear of the day boundary
TEAMS = ("ops", "product", "studio")


def _iso(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _patch_teams(stack: ExitStack, teams=TEAMS, local="ops") -> None:
    by_id = {t: {"id": t, "label": t.title(), "orchestrator": f"{t}-orchestrator"} for t in teams}
    stack.enter_context(mock.patch.object(system_status, "_FLEET_TEAMS", tuple(teams)))
    stack.enter_context(mock.patch.object(system_status, "_PULSE_TEAMS", tuple(teams)))
    stack.enter_context(mock.patch.object(system_status, "GATE_WORKSPACES", tuple(t for t in teams if t != local)))
    stack.enter_context(mock.patch.object(system_status, "LOCAL_OWNER", local))
    stack.enter_context(mock.patch.object(system_status, "_WORKSPACES_BY_ID", by_id))
    stack.enter_context(mock.patch.object(system_status, "TEAM_LABELS", {t: by_id[t]["label"] for t in teams}))


def _card(owner, code, kind="question", *, status="open", expires=None, snoozed=None, subject="Pick one", alert=0,
          parked=0):
    return (owner, code, status, kind, _iso(NOW - 600), None, expires, snoozed, subject, alert, parked)


def _role(owner, name, state, *, kind="standing", since=NOW - 300, labels=None):
    return {"owner": owner, "name": f"{owner}-{name}", "display_label": name.title(), "role_kind": kind,
            "state": state, "state_since_ts": since, "labels": labels or {}}


class TeamStatusOrderTests(unittest.TestCase):
    def test_exactly_five_words_worst_first(self) -> None:
        self.assertEqual(system_status.TEAM_STATUSES, ("waiting_on_you", "down", "stalled", "working", "quiet"))

    def test_precedence_and_nothing_inferred_from_silence(self) -> None:
        status = system_status.team_status
        self.assertEqual(status(waiting=1, observed=True, down=True, stalled=True, working=2), "waiting_on_you")
        self.assertEqual(status(waiting=0, observed=True, down=True, stalled=True, working=2), "down")
        self.assertEqual(status(waiting=0, observed=True, down=False, stalled=True, working=2), "stalled")
        self.assertEqual(status(waiting=0, observed=True, down=False, stalled=False, working=2), "working")
        self.assertEqual(status(waiting=0, observed=True, down=False, stalled=False, working=0), "quiet")
        # Unobserved: never quiet, never down. An open card is desk evidence and still counts.
        self.assertIsNone(status(waiting=0, observed=False, down=True, stalled=True, working=0))
        self.assertEqual(status(waiting=2, observed=False, down=False, stalled=False, working=0), "waiting_on_you")


class TeamWaitingCardsTests(unittest.TestCase):
    def test_any_open_decision_or_action_card_waits_without_a_hand_set_blocker(self) -> None:
        rows = [
            _card("ops", "OS1", "question", subject="Ship the patch?"),
            _card("ops", "OS2", "approval", subject="Approve the rollout"),
            _card("ops", "OS3", "action", subject="Rotate the key"),
            _card("ops", "OS4", "notice"),                                   # an FYI asks for nothing
            _card("ops", "OS5", "question", status="answered"),             # already answered
            _card("ops", "OS6", "question", expires=_iso(NOW - 60)),        # expired
            _card("ops", "OS7", "action", alert=1),                         # a Living Alert is not a blocker
            _card("product", "PS1", "question"),                            # another team's card
        ]
        count, cards = system_status.team_waiting_cards(rows, "ops", NOW)
        self.assertEqual(count, 3)
        self.assertEqual([(c["code"], c["kind"], c["subject"]) for c in cards],
                         [("OS1", "decision", "Ship the patch?"), ("OS2", "decision", "Approve the rollout"),
                          ("OS3", "action", "Rotate the key")])
        self.assertEqual(system_status.team_waiting_cards(rows, "studio", NOW), (0, []))
        self.assertEqual(system_status.team_waiting_cards(None, "ops", NOW), (0, []))

    def test_a_snoozed_card_still_waits_and_is_marked(self) -> None:
        rows = [_card("ops", "OS1", snoozed=_iso(NOW + 3600)), _card("ops", "OS2", snoozed=_iso(NOW - 60))]
        count, cards = system_status.team_waiting_cards(rows, "ops", NOW)
        self.assertEqual(count, 2)
        self.assertEqual([c.get("snoozed") for c in cards], [True, None], "a snooze that has ended is a plain open card")

    def test_an_action_saved_for_later_lives_in_later_and_does_not_wait(self) -> None:
        rows = [_card("ops", "OS1", "action", subject="Move the rack", parked=1),
                _card("ops", "OS2", "action", subject="File sales tax")]
        count, cards = system_status.team_waiting_cards(rows, "ops", NOW)
        self.assertEqual((count, [c["code"] for c in cards]), (1, ["OS2"]), "the unparked Action still waits")
        self.assertEqual(system_status.team_waiting_cards(rows[:1], "ops", NOW), (0, []))
        freed = system_status.with_team_waiting({"owner": "ops", "fleet_status": "working"}, rows[:1], NOW)
        self.assertEqual((freed["status"], freed["waiting_count"]), ("working", 0))

    def test_the_list_is_capped_and_the_count_is_not(self) -> None:
        rows = [_card("ops", f"OS{i}") for i in range(1, 13)]
        count, cards = system_status.team_waiting_cards(rows, "ops", NOW)
        self.assertEqual((count, len(cards)), (12, system_status.TEAM_WAITING_CARDS_MAX))

    def test_an_answered_card_releases_the_team_on_the_next_snapshot(self) -> None:
        cached = {"owner": "ops", "status": "waiting_on_you", "fleet_status": "working", "waiting_count": 1,
                  "waiting_cards": [{"code": "OS1"}]}
        freed = system_status.with_team_waiting(cached, [], NOW)
        self.assertEqual((freed["status"], freed["waiting_count"], freed["waiting_cards"]), ("working", 0, []))
        held = system_status.with_team_waiting({"owner": "ops", "fleet_status": None}, [_card("ops", "OS9")], NOW)
        self.assertEqual((held["status"], held["waiting_count"]), ("waiting_on_you", 1))
        self.assertEqual(cached["status"], "waiting_on_you", "the cached row is copied, never edited")


class PulseStatusTests(unittest.TestCase):
    """collect_business_pulse sets `fleet_status` / `status` from live role evidence alone."""

    def pulse(self, fleet, cards=None, parked=None):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            _patch_teams(stack)
            db = None
            if cards is not None:
                db = Path(tmp) / "steer.db"
                with closing(sqlite3.connect(db)) as conn:
                    conn.execute("""CREATE TABLE items (id INTEGER PRIMARY KEY, owner TEXT, code TEXT, status TEXT,
                                    kind TEXT, urgency TEXT, created_at TEXT, resolved_at TEXT, expires_at TEXT,
                                    snoozed_until TEXT, subject TEXT)""")
                    conn.executemany("""INSERT INTO items (owner, code, status, kind, urgency, created_at, resolved_at,
                                        expires_at, snoozed_until, subject) VALUES (?, ?, 'open', ?, 'normal', ?, NULL,
                                        NULL, ?, ?)""", cards)
                    if parked is not None:
                        conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
                        conn.executemany("INSERT INTO meta (key, value) VALUES (?, '2027-01-05T17:00:00Z')",
                                         [(f"parked_action:{code.upper()}",) for code in parked])
                    conn.commit()
            rows = system_status.collect_business_pulse(system_status.normalize_fleet(fleet), [], db,
                                                        repo_path=Path(tmp), now_ts=NOW)
        return {r["owner"]: r for r in rows}

    def test_a_parked_action_never_hijacks_a_working_team(self) -> None:
        fleet = [_role("ops", "orchestrator", "idle", kind="orchestrator"), _role("ops", "builder", "working")]
        parked = ("ops", "OS1", "action", _iso(NOW - 60), None, "Move the rack")
        rows = self.pulse(fleet, [parked], parked=["OS1"])
        self.assertEqual((rows["ops"]["status"], rows["ops"]["fleet_status"], rows["ops"]["waiting_count"],
                          rows["ops"]["waiting_cards"]), ("working", "working", 0, []))
        rows = self.pulse(fleet, [parked, ("ops", "OS2", "question", _iso(NOW - 60), None, "Ship it?")], parked=["OS1"])
        self.assertEqual((rows["ops"]["status"], rows["ops"]["waiting_count"]), ("waiting_on_you", 1),
                         "an open Decision still waits beside a parked Action")
        rows = self.pulse(fleet, [("ops", "OS3", "question", _iso(NOW - 60), None, "Pick one")], parked=["OS3"])
        self.assertEqual(rows["ops"]["status"], "waiting_on_you", "only an Action can be saved for later")
        rows = self.pulse(fleet, [parked])
        self.assertEqual(rows["ops"]["status"], "waiting_on_you", "an unparked Action waits")

    def test_every_row_carries_the_new_fields(self) -> None:
        rows = self.pulse([_role("ops", "orchestrator", "idle", kind="orchestrator")])
        for row in rows.values():
            for key in ("status", "fleet_status", "roster_count", "seen_ts", "waiting_count", "waiting_cards"):
                self.assertIn(key, row, key)
            self.assertIn(row["status"], (*system_status.TEAM_STATUSES, None))

    def test_a_team_that_reported_nothing_is_unknown_not_quiet(self) -> None:
        rows = self.pulse([_role("ops", "orchestrator", "idle", kind="orchestrator")])
        self.assertEqual((rows["ops"]["status"], rows["ops"]["roster_count"]), ("quiet", 1))
        self.assertIsNone(rows["studio"]["status"])
        self.assertIsNone(rows["studio"]["fleet_status"])
        self.assertEqual(rows["studio"]["roster_count"], 0)

    def test_working_counts_working_roles_over_the_roster(self) -> None:
        rows = self.pulse([_role("product", "orchestrator", "idle", kind="orchestrator"),
                           _role("product", "builder", "working"), _role("product", "docs", "idle")])
        self.assertEqual((rows["product"]["status"], rows["product"]["active_count"], rows["product"]["roster_count"]),
                         ("working", 1, 3))

    def test_a_blocked_role_stalls_the_team_with_no_ready_queue(self) -> None:
        rows = self.pulse([_role("product", "orchestrator", "idle", kind="orchestrator"),
                           _role("product", "builder", "blocked")])
        self.assertEqual(rows["product"]["status"], "stalled")
        self.assertIsNone(rows["product"]["queue_ready"], "stalled never needed a ready queue")

    def test_an_absent_standing_role_is_down_and_a_finished_task_lane_is_not(self) -> None:
        rows = self.pulse([_role("product", "orchestrator", "idle", kind="orchestrator"),
                           _role("product", "builder", "offline"),
                           _role("ops", "orchestrator", "idle", kind="orchestrator"),
                           _role("ops", "lane-cache", "offline", kind="task")])
        self.assertEqual(rows["product"]["status"], "down")
        self.assertEqual(rows["ops"]["status"], "quiet")

    def test_an_absent_orchestrator_is_down(self) -> None:
        rows = self.pulse([_role("ops", "orchestrator", "offline", kind="orchestrator")])
        self.assertEqual(rows["ops"]["status"], "down")

    def test_an_open_action_card_waits_on_you_over_any_fleet_state(self) -> None:
        rows = self.pulse([_role("product", "orchestrator", "idle", kind="orchestrator"),
                           _role("product", "builder", "blocked")],
                          cards=[("product", "PS3", "action", _iso(NOW - 900), None, "Create the API token"),
                                 ("ops", "OS1", "question", _iso(NOW - 900), _iso(NOW + 7200), "Snoozed pick")])
        product = rows["product"]
        self.assertEqual((product["status"], product["fleet_status"], product["waiting_count"]), ("waiting_on_you", "stalled", 1))
        self.assertEqual(product["waiting_cards"], [{"code": "PS3", "kind": "action", "subject": "Create the API token"}])
        self.assertIsNone(product["blocking_code"], "no hand-set or Decision-only blocker is needed")
        # A snoozed card keeps its unobserved team visible as waiting, and raises no fresh alert state.
        ops = rows["ops"]
        self.assertEqual((ops["status"], ops["fleet_status"], ops["waiting_cards"][0].get("snoozed")), ("waiting_on_you", None, True))
        self.assertNotEqual(ops["state"], "waiting_on_you", "a snoozed card does not re-alert through the legacy state")


class PriorityRuleTests(unittest.TestCase):
    def test_seven_and_fourteen_days_never_two_hours(self) -> None:
        self.assertEqual((system_status.FOCUS_DIM_AFTER_SECONDS, system_status.FOCUS_HIDE_AFTER_SECONDS),
                         (7 * 86400, 14 * 86400))
        self.assertEqual(focus_state.TEAM_PRIORITY_MAX, 80)

    def test_view_carries_the_age_and_an_unreadable_stamp_carries_none(self) -> None:
        view = system_status.team_priority_view({"text": "Ship the beta", "set_at": _iso(NOW - 2 * 86400)}, NOW)
        self.assertEqual(view, {"text": "Ship the beta", "set_at": _iso(NOW - 2 * 86400), "age_seconds": 2 * 86400})
        self.assertNotIn("age_seconds", system_status.team_priority_view({"text": "Ship", "set_at": ""}, NOW))
        self.assertNotIn("age_seconds", system_status.team_priority_view({"text": "Ship", "set_at": _iso(NOW + 86400)}, NOW))
        self.assertIsNone(system_status.team_priority_view(None, NOW))
        self.assertIsNone(system_status.team_priority_view({"text": ""}, NOW))

    def test_row_gains_or_loses_the_key(self) -> None:
        row = {"owner": "ops", "priority": {"text": "old"}}
        self.assertNotIn("priority", system_status.with_team_priority(row, {}, NOW))
        got = system_status.with_team_priority(row, {"ops": {"text": "Ship", "set_at": _iso(NOW)}}, NOW)
        self.assertEqual(got["priority"]["text"], "Ship")
        self.assertEqual(row["priority"], {"text": "old"}, "the row is copied")

    def test_validation_is_one_line_of_eighty_characters(self) -> None:
        ok = focus_state.validate_team_priority
        self.assertEqual(ok("  Get artists   through first payout "), "Get artists through first payout")
        self.assertEqual(ok(""), "")
        self.assertEqual(ok("   "), "")
        self.assertEqual(len(ok("x" * 80)), 80)
        for bad in ("x" * 81, "two\nlines", "two\rlines", None, 7, ["a"], {"text": "a"}):
            with self.assertRaises(ValueError, msg=repr(bad)):
                ok(bad)

    def test_stored_map_is_read_tolerantly(self) -> None:
        parsed = focus_state.parse_team_priorities({
            "ops": {"text": "Ship", "set_at": "2026-01-02T03:04:05Z"},
            "product": {"text": "Beta", "set_at": "yesterday"},
            "Bad Owner": {"text": "x", "set_at": "2026-01-02T03:04:05Z"},
            "studio": {"text": ""}, "shop": "nope",
        })
        self.assertEqual(parsed, {"ops": {"text": "Ship", "set_at": "2026-01-02T03:04:05Z"},
                                  "product": {"text": "Beta", "set_at": ""}})
        self.assertEqual(focus_state.parse_team_priorities(None), {})
        self.assertEqual(focus_state.parse_team_priorities([1, 2]), {})
        self.assertIsNone(focus_state.priority_record({"text": "two\nlines"}))
        self.assertIsNone(focus_state.priority_record({"text": "x" * 81}))


class PriorityHttpTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name)
        self.clock = [NOW]
        self.app = deck_pwa.DeckApp(db_path=self.root / "desk.db", token=TOKEN, dry_run_deliveries=True,
                                    config=steer_config.load_steer_config(use_starter_only=True),
                                    now_fn=lambda: dt.datetime.fromtimestamp(self.clock[0], dt.timezone.utc))
        self.owner = sorted(desk_d.OWNERS)[0]
        srv = ThreadingHTTPServer(("127.0.0.1", 0), deck_pwa.make_handler(self.app))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.base = f"http://127.0.0.1:{srv.server_address[1]}"

    def put(self, owner, body, *, token: str = TOKEN, headers=None):
        data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        hdrs = {"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {}), **(headers or {})}
        req = urllib.request.Request(f"{self.base}/api/team/{owner}/priority", data=data, headers=hdrs, method="PUT")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode("utf-8") or "{}")
            finally:
                exc.close()

    def stored(self):
        return system_status.load_team_priorities(self.root / "desk.db")

    def test_save_persists_the_text_and_a_server_stamp(self) -> None:
        status, body = self.put(self.owner, {"text": "  Get artists through first payout  "})
        self.assertEqual(status, 200, body)
        self.assertEqual(body, {"ok": True, "owner": self.owner,
                                "priority": {"text": "Get artists through first payout", "set_at": _iso(NOW), "age_seconds": 0}})
        self.assertEqual(self.stored(), {self.owner: {"text": "Get artists through first payout", "set_at": _iso(NOW)}})

    def test_changes_reach_only_the_configured_orchestrator_once_in_order(self) -> None:
        calls = queue.Queue()
        release = threading.Event()
        self.addCleanup(release.set)

        def deliver(*args):
            calls.put(args)
            release.wait(10)  # Holding delivery must not hold any PUT, including the next edit.
            raise OSError("unreachable")

        self.app.dry_run_deliveries = False
        self.app.transport = mock.Mock(deliver=deliver)
        owner = next(iter(steer_cli.ALLOWLISTED_BUSINESSES))
        target = "custom-lead"
        local = desk_d.LOCAL_OWNER
        self.app.config = {"workspaces": [{"id": owner, "orchestrator": target},
                                         {"id": local, "orchestrator": desk_d.OWNERS[local][1]}]}
        warning = "Not an approval for spending, mail to anyone else, deletion, or publication."
        self.assertEqual(self.put(owner, {"text": "Ship first"})[0], 200)
        self.assertEqual(calls.get(timeout=2), (owner, target, f'Desk priority update for {owner}: "Ship first". {warning}'))
        for body in ({"text": " Ship  first "}, {"renew": True}, {"text": "Next"}, {"text": ""}, {"text": ""}):
            self.assertEqual(self.put(owner, body)[0], 200)
        self.assertEqual(self.stored(), {})
        release.set()
        self.assertEqual(calls.get(timeout=2), (owner, target, f'Desk priority update for {owner}: "Next". {warning}'))
        self.assertEqual(calls.get(timeout=2), (owner, target, f"Desk priority update for {owner}: cleared (no active team priority set)."))
        self.assertEqual(self.put(local, {"text": "Local"})[0], 200)
        self.assertEqual(calls.get(timeout=2), (local, desk_d.OWNERS[local][1], f'Desk priority update for {local}: "Local". {warning}'))
        self.assertEqual(self.stored()[local]["text"], "Local")

    def test_missing_orchestrator_keeps_the_save_silent(self) -> None:
        self.app.dry_run_deliveries = False
        self.app.transport = mock.Mock()
        self.app.config = {"workspaces": [{"id": self.owner}]}
        self.assertEqual(self.put(self.owner, {"text": "Finish the draft"})[0], 200)
        self.assertEqual(self.stored()[self.owner]["text"], "Finish the draft")
        self.app.transport.deliver.assert_not_called()

    def test_reply_option_and_dump_add_one_line_only_for_their_owner(self) -> None:
        d = self.app._open()
        self.addCleanup(d.close)
        other = next(o for o in desk_d.OWNERS if o != self.owner)

        def prompts():
            return (d._format_reply_prompt("Q1", "A", _iso(NOW), owner=self.owner),
                    d._format_dump_prompt("D1", "Test", _iso(NOW), owner=self.owner))

        before = prompts()
        self.assertTrue(all("Current team priority:" not in p for p in before))
        self.put(other, {"text": "Private to another team"})
        self.assertEqual(prompts(), before)
        self.put(self.owner, {"text": "Ship\tfirst"})
        suffix = "\nCurrent team priority: Ship first"
        self.assertEqual(prompts(), tuple(p + suffix for p in before))
        card = d.create_item(owner=self.owner, target_agent=desk_d.OWNERS[self.owner][1], kind="question",
                             subject="Pick one", body="Which?", options=[{"key": "A", "label": "One"}, {"key": "B", "label": "Two"}])
        d.decide_item(card["code"], "option", "A: One")
        d.submit_pwa_dump(owner=self.owner, text="Review the new flow")
        rows = d.conn.execute("SELECT prompt_text FROM deliveries ORDER BY id").fetchall()
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertEqual(row[0].count(suffix), 1)
            self.assertNotIn("Private to another team", row[0])
        self.put(self.owner, {"text": ""})
        self.assertEqual(prompts(), before)

    def cli(self, *args, user=steer_cli.OPERATOR_USERNAME, status=0):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out), mock.patch.dict(os.environ, STEER_URL=""):
            rc = steer_cli.main(["priority", *args], override_user=user, db_path=self.root / "desk.db",
                                snapshot_base_dir=self.root, herdr_app_home=self.root)
        self.assertEqual(rc, status, out.getvalue())
        return out.getvalue().strip()

    def test_priority_lookup_local_remote_and_workspace_snapshot(self) -> None:
        biz = next(iter(steer_cli.ALLOWLISTED_BUSINESSES))
        local = desk_d.LOCAL_OWNER
        self.assertEqual(self.cli("--owner", biz), "No team priority set.")
        self.put(biz, {"text": "Ship first"})
        self.put(local, {"text": "Local only"})
        stored = self.stored()
        self.assertEqual(self.cli("--owner", biz), f"{biz}: Ship first")
        self.assertEqual(json.loads(self.cli("--json"))["priorities"], stored)
        self.cli("--owner", biz.upper(), status=1)
        token = self.root / "token"
        token.write_text(TOKEN)
        token.chmod(0o600)
        (self.root / "steer.json").write_text(json.dumps({"url": self.base}))
        (self.root / "steer.json").chmod(0o600)
        pulse = [{"owner": o, "priority": record} for o, record in stored.items()]
        with mock.patch.object(self.app, "get_system_status", return_value={"pulse": pulse}):
            remote = self.cli("--remote", "--token-file", str(token), "--owner", biz, "--json", user="laptop")
        self.assertEqual(json.loads(remote)["priorities"], {biz: stored[biz]})
        (self.root / biz).mkdir()
        with closing(self.app._open(read_only=True)) as d:
            inbox_sync.export_business_card_snapshots(d, self.root)
        self.assertNotIn("Local only", (self.root / biz / steer_cli.SNAPSHOT_FILENAME).read_text())
        user = f"{biz}-agent"
        self.assertEqual(json.loads(self.cli("--json", user=user))["priorities"], {biz: stored[biz]})
        for args in (("--owner", local), ("--db", "other.db"), ("--remote",), ("--url", self.base)):
            self.cli(*args, user=user, status=1)
        self.assertEqual(self.stored(), stored)

    def test_snapshot_rows_carry_it_and_age_it(self) -> None:
        self.put(self.owner, {"text": "Ship the beta"})
        row = system_status.with_team_priority({"owner": self.owner}, self.stored(), NOW + 9 * 86400)
        self.assertEqual((row["priority"]["text"], row["priority"]["age_seconds"]), ("Ship the beta", 9 * 86400))

    def test_renew_keeps_the_words_and_moves_the_stamp(self) -> None:
        self.put(self.owner, {"text": "Ship the beta"})
        self.clock[0] = NOW + 8 * 86400
        status, body = self.put(self.owner, {"renew": True})
        self.assertEqual((status, body["priority"]), (200, {"text": "Ship the beta", "set_at": _iso(NOW + 8 * 86400), "age_seconds": 0}))

    def test_clear_removes_it_and_renewing_nothing_is_refused(self) -> None:
        self.put(self.owner, {"text": "Ship the beta"})
        status, body = self.put(self.owner, {"text": ""})
        self.assertEqual((status, body["priority"]), (200, None))
        self.assertEqual(self.stored(), {})
        self.assertEqual(self.put(self.owner, {"renew": True})[0], 400)

    def test_only_the_two_exact_bodies_are_accepted(self) -> None:
        self.put(self.owner, {"text": "Keep me"})
        for bad in ({}, {"text": "a", "renew": True}, {"renew": False}, {"renew": None}, {"renew": 1},
                    {"renew": "yes"}, {"text": None}, {"text": 5},
                    {"text": "x" * 81}, {"text": "two\nlines"}, {"text": "a", "set_at": "2020-01-01T00:00:00Z"},
                    {"text": "a", "owner": "other"}, ["text"], "text", b"not json"):
            status, _ = self.put(self.owner, bad)
            self.assertEqual(status, 400, repr(bad))
        self.assertEqual(self.stored()[self.owner]["text"], "Keep me", "a refused write changes nothing")

    def test_unknown_workspace_and_missing_auth_write_nothing(self) -> None:
        self.assertEqual(self.put("nosuchteam", {"text": "x"})[0], 404)
        self.assertEqual(self.put("Bad%20Owner", {"text": "x"})[0], 404)
        self.assertIn(self.put(self.owner, {"text": "x"}, token="")[0], (401, 403))
        self.assertIn(self.put(self.owner, {"text": "x"}, token="wrong-token-0123456789")[0], (401, 403))
        self.assertEqual(self.stored(), {})

    def test_a_cross_site_write_is_refused(self) -> None:
        status, _ = self.put(self.owner, {"text": "x"}, token="", headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"})
        self.assertIn(status, (401, 403))
        self.assertEqual(self.stored(), {})


class NoAgentWritePathTests(unittest.TestCase):
    """The priority is the operator's: no CLI verb or flag writes it, and no card is ever raised about it."""

    def test_priority_cli_only_accepts_lookup_flags(self) -> None:
        cli = (ROOT / "steer_cli.py").read_text(encoding="utf-8")
        self.assertNotIn("team_priorit", cli)
        self.assertNotIn("/priority", cli)
        self.assertNotIn("set_team_priority", cli)
        parser = steer_cli.build_parser()
        verbs = next(a for a in parser._actions if getattr(a, "choices", None)).choices
        self.assertEqual({a.dest for a in verbs["priority"]._actions},
                         {"help", "owner", "db", "url", "remote", "token_file", "json"})

    def test_the_only_writer_is_the_operator_route(self) -> None:
        writers = []
        for path in sorted(ROOT.glob("*.py")):
            text = path.read_text(encoding="utf-8")
            if "VALUES ('team_priorities'" in text:
                writers.append(path.name)
            if path.name not in ("desk_d.py", "deck_pwa.py"):
                self.assertNotIn(".set_team_priority(", text, path.name)
        # desk_d.set_team_priority is the product's one writer; demo_mode seeds its throwaway sandbox database.
        self.assertEqual(writers, ["demo_mode.py", "desk_d.py"])
        deck = (ROOT / "deck_pwa.py").read_text(encoding="utf-8")
        self.assertEqual(deck.count("d.set_team_priority("), 1)
        self.assertEqual(deck.count("app.set_team_priority("), 1)

    def test_dry_run_saving_a_priority_raises_no_card_and_wakes_no_agent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = deck_pwa.DeckApp(db_path=Path(tmp) / "desk.db", token=TOKEN, dry_run_deliveries=True,
                                   config=steer_config.load_steer_config(use_starter_only=True))
            owner = sorted(desk_d.OWNERS)[0]
            app.transport = mock.Mock()
            app.set_team_priority(owner, {"text": "Ship the beta"})
            app.set_team_priority(owner, {"renew": True})
            app.transport.deliver.assert_not_called()
            with closing(sqlite3.connect(Path(tmp) / "desk.db")) as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM items").fetchone()[0], 0)
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                for table in tables & {"deliveries", "outbox", "delivery_queue"}:
                    self.assertEqual(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0, table)


class DemoTeamsTests(unittest.TestCase):
    def test_demo_snapshot_shows_the_five_word_contract_and_seeded_priorities(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "demo.db"
            demo_mode.seed_demo_workspace(db, root / "assets", root / "balance-deck" / "deck.json")
            snap = demo_mode.build_demo_system_status(steer_config.load_steer_config(use_starter_only=True),
                                                      lambda: dt.datetime.now(dt.timezone.utc), db)
        rows = {r["owner"]: r for r in snap["pulse"]}
        for row in rows.values():
            self.assertIn(row["status"], system_status.TEAM_STATUSES)
            self.assertGreaterEqual(row["roster_count"], row["active_count"])
        waiting = [r for r in rows.values() if r["status"] == "waiting_on_you"]
        self.assertTrue(waiting)
        for row in waiting:
            self.assertEqual(len(row["waiting_cards"]), min(row["waiting_count"], system_status.TEAM_WAITING_CARDS_MAX))
        ages = sorted(r["priority"]["age_seconds"] // 86400 for r in rows.values() if r.get("priority"))
        self.assertEqual(ages, [2, 9], "one fresh priority and one past the 7-day dim")
        self.assertTrue(any("priority" not in r for r in rows.values()), "one team shows the Add priority state")


if __name__ == "__main__":
    unittest.main()
