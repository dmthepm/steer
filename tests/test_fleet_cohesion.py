"""D248: System -> Fleet sees every configured team (no stale 2-team caps or dropped runtimes)."""
from __future__ import annotations

import json
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import textwrap
import unittest
from contextlib import ExitStack, closing
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import focus_state
import system_status

TEAMS = ("ops", "product", "studio", "shop", "personal")
PRIORITY = ("ops", "product")
LABELS = {"ops": "Ops", "product": "Product", "studio": "Studio", "shop": "Shop", "personal": "Personal"}
NOW = 1_800_036_000.0  # mid-morning Pacific, clear of the day boundary


def _fake_bin(root: Path, name: str, body: str) -> str:
    path = root / ("fixture-" + name)
    path.write_text(f"#!{sys.executable}\n" + textwrap.dedent(body))
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


def _patch_teams(stack: ExitStack, teams=TEAMS, priority=PRIORITY, local="ops") -> None:
    by_id = {t: {"id": t, "label": LABELS.get(t, t.title()), "orchestrator": f"{t}-orchestrator"} for t in teams}
    stack.enter_context(mock.patch.object(system_status, "_FLEET_TEAMS", tuple(teams)))
    stack.enter_context(mock.patch.object(system_status, "_PULSE_TEAMS", tuple(priority)))
    stack.enter_context(mock.patch.object(system_status, "GATE_WORKSPACES", tuple(t for t in teams if t != local)))
    stack.enter_context(mock.patch.object(system_status, "LOCAL_OWNER", local))
    stack.enter_context(mock.patch.object(system_status, "_WORKSPACES_BY_ID", by_id))
    stack.enter_context(mock.patch.object(system_status, "TEAM_LABELS", {t: by_id[t]["label"] for t in teams}))


def _cards_db(root: Path, rows) -> Path:
    db = root / "steer.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("""CREATE TABLE items (id INTEGER PRIMARY KEY, owner TEXT, code TEXT, status TEXT, kind TEXT,
                        urgency TEXT, created_at TEXT, resolved_at TEXT, expires_at TEXT, snoozed_until TEXT,
                        subject TEXT)""")
        # A row may end with a seventh value, the card's subject.
        conn.executemany("""INSERT INTO items (owner, code, status, kind, urgency, created_at, resolved_at,
                            expires_at, snoozed_until, subject) VALUES (?, ?, ?, ?, 'normal', ?, ?, NULL, NULL, ?)""",
                         [(*row[:6], row[6] if len(row) > 6 else None) for row in rows])
        conn.commit()
    return db


def _iso(ts: float) -> str:
    import datetime as dt
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class HcFleetAppsTests(unittest.TestCase):
    def test_single_user_live_panes_use_their_named_workspace(self):
        with ExitStack() as stack:
            _patch_teams(stack, teams=("ops", "product"))
            stack.enter_context(mock.patch.object(system_status, "_RT_CFG", {"single_user": True}))
            stack.enter_context(mock.patch.object(system_status, "_hc_get_foreground", return_value=(
                "working", "codex", {"state": "live", "status_ms": NOW * 1000,
                                     "working_started_at": NOW - 720, "status": {"app": "codex"},
                                     "foreground": {"argv": ["codex", "-m", "gpt-6-sol"]}},
            )))
            fleet = system_status._resolve_hc_rows("hc", [
                {"name": "product-lane-release", "term": {"address": "t1"}},
                {"name": "ops-orchestrator", "term": {"address": "t2"}},
            ], {})
        self.assertEqual([agent["owner"] for agent in fleet], ["product", "ops"])
        focus = system_status.project_live_focus(fleet, {}, TEAMS, now=NOW)
        self.assertEqual(focus["product"]["running"], [
            {"title": "Lane Release", "elapsed": "12m", "model": "gpt-6-sol", "app": "codex"},
        ])

    def test_every_verifiable_runtime_puts_a_row_on_fleet(self):
        for app in ("claude", "claude-code", "codex", "antigravity", "agy"):
            self.assertIn(app, system_status.HC_FLEET_APPS)
        self.assertTrue(set(system_status.HC_RUNTIME_FOREGROUNDS) <= set(system_status.HC_FLEET_APPS))
        self.assertGreaterEqual(system_status.HC_GET_MAX, 12)

    def test_claude_code_and_agy_hc_lanes_reach_the_local_team(self):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            root = Path(tmp)
            terms = [
                {"name": "ops-orchestrator", "address": "t1", "agent": "claude"},
                {"name": "ops-lane-cache", "address": "t2", "agent": "claude-code"},
                {"name": "ops-lane-docs", "address": "t3", "status": {"app": "agy"}},
                {"name": "ops-scratch", "address": "t4", "agent": "vim"},
            ]
            hc = _fake_bin(root, "hc", f"""
                import json, sys
                TERMS = {json.dumps(terms)!r}
                terms = json.loads(TERMS)
                if sys.argv[1:] == ["ls", "--json"]:
                    print(json.dumps({{"terminals": terms}}))
                    raise SystemExit(0)
                addr = sys.argv[2]
                t = next(t for t in terms if t["address"] == addr)
                app = t.get("agent") or t["status"]["app"]
                fg = {{"claude-code": "claude"}}.get(app, app)
                print(json.dumps({{"address": addr, "name": t["name"], "state": "live",
                                  "foreground": {{"name": fg, "argv": [fg]}},
                                  "status": {{"app": app, "state": "working"}}}}))
            """)
            _patch_teams(stack, teams=("ops",), priority=("ops",))
            stack.enter_context(mock.patch.object(system_status.shutil, "which",
                                                  side_effect=lambda n: hc if n == "hc" else None))
            stack.enter_context(mock.patch.object(system_status, "GATE_WORKSPACES", ()))
            fleet = system_status.collect_fleet()
        by_name = {a["name"]: a for a in fleet}
        self.assertEqual(set(by_name), {"ops-orchestrator", "ops-lane-cache", "ops-lane-docs"})
        self.assertEqual(by_name["ops-lane-cache"]["state"], "working")
        self.assertEqual(by_name["ops-lane-cache"]["app"], "claude-code")
        self.assertEqual(by_name["ops-lane-docs"]["state"], "working")
        self.assertEqual(by_name["ops-lane-docs"]["app"], "agy")


class GateFleetDiscoveryTests(unittest.TestCase):
    GATE = """
        import json, sys
        biz, flag = sys.argv[1], sys.argv[2]
        ROSTER = {
            "product": ["product-design", "product-orchestrator", "--evil", "product-proj-checkout"],
            "studio": ["studio-orchestrator", "studio-editor", "studio-editor"],
            "personal": [],
        }
        if flag == "--list":
            if biz == "shop":
                raise SystemExit(2)  # list failure: fall back to the orchestrator alone
            print(json.dumps({"result": {"agents": [{"name": n} for n in ROSTER.get(biz, [])]}}))
            raise SystemExit(0)
        name = sys.argv[3]
        if name == "personal-orchestrator":
            raise SystemExit(1)  # gate miss: offline
        status = "working" if name in ("studio-editor", "shop-orchestrator") else "idle"
        print(json.dumps({"result": {"agent": {"agent_status": status, "agent": "claude"}}}))
    """

    def _run(self):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            gp = _fake_bin(Path(tmp), "gate-prompt", self.GATE)
            _patch_teams(stack)
            stack.enter_context(mock.patch.object(system_status.shutil, "which",
                                                  side_effect=lambda n: gp if n == "gate-prompt" else None))
            stack.enter_context(mock.patch.object(system_status.Path, "home", return_value=Path(tmp)))
            return system_status.collect_fleet()

    def test_every_non_local_workspace_lists_its_roles(self):
        fleet = self._run()
        names = [(a["owner"], a["name"]) for a in fleet]
        # Non-full-team workspaces now show every listed role, orchestrator first, deduped and validated.
        self.assertEqual([n for o, n in names if o == "product"],
                         ["product-orchestrator", "product-design", "product-proj-checkout"])
        self.assertEqual([n for o, n in names if o == "studio"], ["studio-orchestrator", "studio-editor"])
        self.assertNotIn("--evil", [n for _o, n in names])
        self.assertNotIn("ops", {o for o, _n in names}, "the local workspace comes from hc, not gate-prompt")

    def test_list_failure_or_empty_list_falls_back_to_orchestrator(self):
        fleet = self._run()
        shop = [a for a in fleet if a["owner"] == "shop"]
        personal = [a for a in fleet if a["owner"] == "personal"]
        self.assertEqual([(a["name"], a["state"]) for a in shop], [("shop-orchestrator", "working")])
        self.assertEqual([(a["name"], a["state"]) for a in personal], [("personal-orchestrator", "offline")])

    def test_working_role_on_a_non_priority_workspace_is_reported(self):
        fleet = self._run()
        editor = next(a for a in fleet if a["name"] == "studio-editor")
        self.assertEqual(editor["state"], "working")
        self.assertEqual(editor["team_label"], "Studio")

    def test_list_roles_is_bounded_and_falls_back_on_garbage(self):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            _patch_teams(stack)
            many = _fake_bin(Path(tmp), "many", """
                import json
                print(json.dumps({"result": {"agents": [{"name": f"studio-r{i:02d}"} for i in range(40)]}}))
            """)
            junk = _fake_bin(Path(tmp), "junk", "print('not json')\n")
            listed = system_status._gate_list_roles(many, "studio", {})
            self.assertEqual(len(listed), system_status.GATE_LIST_MAX_ROLES)
            self.assertEqual(listed[0], "studio-orchestrator", "orchestrator is always reserved first even if omitted from --list")
            self.assertEqual(system_status._gate_list_roles(junk, "studio", {}), ["studio-orchestrator"])
            self.assertEqual(system_status._gate_list_roles(str(Path(tmp) / "missing"), "studio", {}),
                             ["studio-orchestrator"])

    def test_partial_list_omitting_orchestrator_still_detects_dead_orchestrator(self):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            _patch_teams(stack)
            gp = _fake_bin(Path(tmp), "gate-prompt", """
                import json, sys
                biz, flag = sys.argv[1], sys.argv[2]
                if flag == "--list":
                    # Surviving worker listed, orchestrator missing.
                    print(json.dumps({"result": {"agents": [{"name": f"{biz}-worker"}]}}))
                elif flag == "--get":
                    name = sys.argv[3]
                    if name.endswith("-orchestrator"):
                        sys.exit(1)
                    print(json.dumps({"result": {"agent": {"name": name, "agent": "codex", "agent_status": "working"}}}))
            """)
            stack.enter_context(mock.patch.object(system_status.shutil, "which",
                                             side_effect=lambda c: gp if c == "gate-prompt" else None))
            stack.enter_context(mock.patch.object(system_status.Path, "home", return_value=Path(tmp)))
            fleet = system_status.collect_fleet(probe_agents=True)
            studio_health = system_status.team_health(fleet, "studio")
            self.assertTrue(studio_health["orchestrator_down"])
            self.assertEqual(studio_health["orchestrator_state"], "offline")
            worker = next(a for a in fleet if a["name"] == "studio-worker")
            self.assertEqual(worker["state"], "working")

    def test_slow_gates_respect_refresh_deadline_prioritize_orchestrators_and_mark_unknown(self):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            _patch_teams(stack)
            gp = _fake_bin(Path(tmp), "gate-prompt", """
                import json, sys, time
                biz, flag = sys.argv[1], sys.argv[2]
                if flag == "--list":
                    print(json.dumps({"result": {"agents": [
                        {"name": f"{biz}-orchestrator"},
                        {"name": f"{biz}-slow-1"},
                        {"name": f"{biz}-slow-2"},
                    ]}}))
                elif flag == "--get":
                    name = sys.argv[3]
                    if not name.endswith("-orchestrator"):
                        time.sleep(2.0)
                    print(json.dumps({"result": {"agent": {"name": name, "agent": "claude", "agent_status": "idle"}}}))
            """)
            stack.enter_context(mock.patch.object(system_status.shutil, "which",
                                             side_effect=lambda c: gp if c == "gate-prompt" else None))
            stack.enter_context(mock.patch.object(system_status.Path, "home", return_value=Path(tmp)))
            stack.enter_context(mock.patch.object(system_status, "GATE_LIST_BUDGET_SEC", 0.6))
            stack.enter_context(mock.patch.object(system_status, "GATE_TOTAL_BUDGET_SEC", 0.9))
            stack.enter_context(mock.patch.object(system_status, "GATE_GET_TIMEOUT_SEC", 1.5))
            stack.enter_context(mock.patch.object(system_status, "GATE_MAX_WORKERS", 4))
            t0 = time.monotonic()
            fleet = system_status.collect_fleet(probe_agents=True)
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 2.0, f"refresh exceeded bounded deadline: {elapsed:.2f}s")
            by_name = {a["name"]: a["state"] for a in fleet}
            # All 4 non-local orchestrators prioritized first and resolved cleanly.
            for biz in ("product", "studio", "shop", "personal"):
                self.assertEqual(by_name[f"{biz}-orchestrator"], "idle")
            # Slow worker probes beyond budget explicitly return "unknown".
            slow_states = [by_name[n] for n in by_name if "-slow-" in n]
            self.assertTrue(slow_states and all(s == "unknown" for s in slow_states), slow_states)


class PulseCardsTests(unittest.TestCase):
    def test_dynamic_placeholders_cover_three_plus_owners_and_zero(self):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            _patch_teams(stack)
            db = _cards_db(Path(tmp), [
                (owner, f"A{i + 1}", "open", "question", _iso(NOW - 60), None)
                for i, owner in enumerate(("ops", "product", "studio", "shop", "personal", "stranger"))
            ])
            rows = system_status._pulse_cards(db, NOW - 3600)
            self.assertEqual(sorted(r[0] for r in rows), sorted(TEAMS))
            self.assertEqual([r[0] for r in system_status._pulse_cards(db, NOW - 3600, ("studio",))], ["studio"])
            self.assertEqual(system_status._pulse_cards(db, NOW - 3600, ()), [])
            self.assertIsNone(system_status._pulse_cards(None, NOW))
            self.assertIsNone(system_status._pulse_cards(Path(tmp) / "missing.db", NOW))

    def test_no_hardcoded_two_owner_filter(self):
        source = Path(system_status.__file__).read_text()
        self.assertNotIn("owner IN (?, ?)", source)


class BusinessPulseTests(unittest.TestCase):
    def _pulse(self, fleet, cards=(), pools=(), iw=None):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            _patch_teams(stack)
            db = _cards_db(Path(tmp), list(cards))
            rows = system_status.collect_business_pulse(fleet, list(pools), db, repo_path=Path(tmp), now_ts=NOW)
            if iw is not None:
                system_status.order_pulse_rows(system_status.attach_incident_badges(rows, iw))
            return rows

    def test_every_configured_workspace_gets_a_row_and_working_teams_lead(self):
        fleet = [
            {"owner": "studio", "name": "studio-orchestrator", "state": "idle"},
            {"owner": "studio", "name": "studio-editor", "state": "working", "state_since_ts": NOW - 60},
            {"owner": "shop", "name": "shop-orchestrator", "state": "working", "state_since_ts": NOW - 60},
            {"owner": "ops", "name": "ops-orchestrator", "state": "idle"},
            {"owner": "product", "name": "product-orchestrator", "state": "idle"},
        ]
        rows = self._pulse(fleet, cards=[("product", "P7", "resolved", "question", _iso(NOW - 600), _iso(NOW - 300))])
        owners = [r["owner"] for r in rows]
        self.assertEqual(sorted(owners), sorted(TEAMS))
        self.assertEqual(owners[:2], ["studio", "shop"], "working non-priority teams are never hidden or buried")
        by = {r["owner"]: r for r in rows}
        self.assertEqual(by["studio"]["state"], "moving")
        self.assertEqual(by["studio"]["team_label"], "Studio")
        self.assertEqual(by["studio"]["active_count"], 1)
        self.assertEqual(by["product"]["resolved_today"], 1)
        tiers = [system_status.pulse_row_tier(r) for r in rows]
        self.assertEqual(tiers, sorted(tiers))

    def test_waiting_card_on_non_priority_team_is_active(self):
        rows = self._pulse([], cards=[("shop", "S12", "open", "approval", _iso(NOW - 60), None)])
        self.assertEqual(rows[0]["owner"], "shop")
        self.assertEqual(rows[0]["state"], "waiting_on_you")
        self.assertEqual(rows[0]["blocking_code"], "S12")

    def test_a_code_twin_stored_in_another_spelling_keeps_its_code_and_subject(self):
        # Security round on 6f97e18: real legacy twins are stored as "A1" in one workspace and "a1" in another.
        # The row counted the lowercase card but dropped its code and subject, so its pill said nothing. The code
        # is read uppercased, as the server finds a card by it; the owner beside it is untouched.
        opened = _iso(NOW - 60)
        rows = self._pulse([], cards=[
            ("shop", "A1", "open", "question", opened, None, "Shop twin"),
            ("studio", "a1", "open", "question", opened, None, "Studio twin"),
            ("studio", "a2", "open", "question", opened, None, "Second"),
        ])
        got = {r["owner"]: (r["state"], r["blocking_code"], r["blocking_subject"], r["open_cards"]) for r in rows}
        self.assertEqual(got["shop"], ("waiting_on_you", "A1", "Shop twin", 1))
        self.assertEqual(got["studio"], ("waiting_on_you", "A1", "Studio twin", 2))
        # Security round on c340319: the first cut trimmed and Unicode-uppercased the stored value. The server
        # finds a card with SQLite's UPPER(code), which does neither, so a padded " a1" is NOT the card A1: its
        # subject was shown on a link that opens the other A1 of the same workspace. The raw stored value must be
        # the ASCII card grammar; anything else is counted but names no card.
        not_a_code = (" a1", "a1 ", "a1\n", "\ta1", "ß1", "ſ1", "ı1", "Ａ1", "a１", "K1".replace("K", "K"),
                      "a0", "abcd1", "a1b", "a 1", "")
        for bad in not_a_code:
            with self.subTest(stored=bad):
                rows = self._pulse([], cards=[
                    ("studio", bad, "open", "question", opened, None, "Not this one"),
                    ("studio", "A1", "open", "question", opened, None, "The real A1"),
                ])
                row = {r["owner"]: r for r in rows}["studio"]
                self.assertEqual((row["blocking_code"], row["blocking_subject"], row["open_cards"]), ("A1", "The real A1", 2))
                alone = {r["owner"]: r for r in self._pulse([], cards=[("studio", bad, "open", "question", opened, None, "x")])}["studio"]
                self.assertEqual((alone["blocking_code"], alone["blocking_subject"], alone["open_cards"]), (None, None, 1))
        self.assertEqual([system_status._stored_card_code(v) for v in ("a1", "Ab7", "ZZZ99999", 7, None, b"a1")],
                         ["A1", "AB7", "ZZZ99999", None, None, None])
        self.assertEqual([system_status._stored_card_code(v) for v in not_a_code], [None] * len(not_a_code))

    def test_an_alerts_card_code_is_read_by_the_same_one_rule(self):
        # Security round on c340319: the issue's card code was trimmed and Unicode-uppercased too, so " s12" read
        # as S12, "ß1" as SS1 and "ſ1" as S1: each an "Open card" for a card the issue never named.
        stored = {"WEB-1": "S12", "WEB-2": "s12", "WEB-3": " s12", "WEB-4": "s12 ", "WEB-5": "ß1", "WEB-6": "ſ1", "WEB-7": None}
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "state.db"
            with closing(sqlite3.connect(db)) as conn:
                conn.executescript("""
                    CREATE TABLE meta (key TEXT, value TEXT);
                    CREATE TABLE runs (id INTEGER PRIMARY KEY, business TEXT, finished_at REAL, ok INTEGER);
                    CREATE TABLE mutes (business TEXT, short_id TEXT);
                    CREATE TABLE breaker_state (business TEXT, tripped INTEGER, reset_at REAL);
                    CREATE TABLE wakes (business TEXT, ts REAL, status TEXT);
                    CREATE TABLE steer_intents (business TEXT, ts REAL, status TEXT);
                    CREATE TABLE issues (business TEXT, issue_id TEXT, short_id TEXT, severity TEXT, status TEXT,
                                         user_count INTEGER, count INTEGER, last_seen TEXT, permalink TEXT,
                                         steer_card_code TEXT);
                """)
                conn.execute("INSERT INTO meta VALUES ('schema_version', ?)", (system_status.INCIDENT_WATCH_SCHEMA_VERSION,))
                conn.executemany("INSERT INTO issues VALUES ('shop', ?, ?, 'P0', 'open', 1, 1, ?, NULL, ?)",
                                 [(str(100 + n), sid, _iso(NOW - n), code) for n, (sid, code) in enumerate(stored.items())])
                conn.commit()
            iw = system_status.collect_incident_watch(db, now=NOW)
        self.assertEqual((iw["ok"], iw["error"]), (True, None))
        self.assertEqual({a["short_id"]: a["steer_card_code"] for a in iw["active_alerts"]},
                         {"WEB-1": "S12", "WEB-2": "S12", "WEB-3": None, "WEB-4": None, "WEB-5": None, "WEB-6": None, "WEB-7": None})

    def test_waiting_row_says_which_card_and_how_many(self):
        # D440: "Waiting on you" alone left the operator asking "for what?". The row carries the blocking card's
        # own subject (the card blocking_code names, never another's) and open_cards counts all that wait.
        opened = _iso(NOW - 60)
        rows = self._pulse([], cards=[
            ("shop", "S12", "open", "approval", opened, None, "  Ship the\nspring   catalogue? "),
            ("shop", "S13", "open", "question", opened, None, "Second question"),
            ("shop", "S14", "open", "notice", opened, None, "An FYI is not waiting on anyone"),
            ("studio", "T1", "resolved", "question", opened, opened, "Answered already"),
        ])
        by = {r["owner"]: r for r in rows}
        shop = by["shop"]
        self.assertEqual((shop["state"], shop["blocking_code"], shop["blocking_subject"], shop["open_cards"]),
                         ("waiting_on_you", "S12", "Ship the spring catalogue?", 2))
        self.assertEqual((by["studio"]["blocking_code"], by["studio"]["blocking_subject"]), (None, None))
        long = self._pulse([], cards=[("shop", "S12", "open", "question", opened, None, "word " * 60)])[0]
        self.assertLessEqual(len(long["blocking_subject"]), system_status._PULSE_SUBJECT_LIMIT)
        # The Pulse text rule still holds: a subject that reads like a path or a credential is left out, and
        # the row keeps its code.
        # Security round on 8355b9f: the subject was cut to 400 characters before it was screened, so a path past
        # that point went unseen and the row showed the first 80. It is screened whole, or left out when too long.
        over = 400
        late_path = "Ship the spring catalogue today " + "and the next one too " * 20 + "see /srv/app/.env"
        self.assertGreater(late_path.index("/srv"), over)
        for private in ("Rotate /srv/app/.env today?", "token: abc123 ok to use?", None, late_path,
                        ("word " * 60 + "see /srv/app/.env")[-over:], "plain words " * 40):
            with self.subTest(subject=private):
                row = self._pulse([], cards=[("shop", "S12", "open", "question", opened, None, private)])[0]
                self.assertEqual((row["state"], row["blocking_code"], row["blocking_subject"]), ("waiting_on_you", "S12", None))

    def test_down_orchestrator_on_non_priority_team_is_active(self):
        rows = self._pulse([{"owner": "personal", "name": "personal-orchestrator", "state": "shell", "app": "bash"}])
        self.assertEqual((rows[0]["owner"], rows[0]["state"]), ("personal", "down"))

    def test_quota_only_marks_teams_with_demand(self):
        pools = [{"id": "claude-primary", "used_pct": 100, "window_end": NOW + 3600}]
        fleet = [{"owner": "studio", "name": "studio-orchestrator", "state": "idle",
                  "labels": {"studio.queue_ready": "4"}}]
        by = {r["owner"]: r["state"] for r in self._pulse(fleet, pools=pools)}
        self.assertEqual(by["ops"], "quota")
        self.assertEqual(by["product"], "quota")
        self.assertEqual(by["studio"], "quota", "ready work blocked by quota")
        self.assertEqual(by["shop"], "quiet", "an idle team with nothing queued stays calm")

    def test_incident_lifts_a_quiet_team_and_priority_breaks_ties(self):
        iw = {"businesses": [{"business": "personal", "active_p0": 1, "active_p1": 0}]}
        rows = self._pulse([], iw=iw)
        self.assertEqual(rows[0]["owner"], "personal")
        self.assertIn("incident", rows[0])
        quiet = [r["owner"] for r in rows[1:]]
        self.assertEqual(quiet, ["ops", "product", "studio", "shop"], "priority first, then config order")


# HS658 Security HOLD r4: the collector's real Pulse rows, rendered by the real Live card and Focus Sheet. A quiet row
# is no observation (never ALL CLEAR), a ready queue is shown, and only caught_up or measured idle reads clear.
_RENDER_PROBE = r"""
import fs from "node:fs"; import path from "node:path"; import vm from "node:vm";
const ROOT = process.cwd();
const core = await import(path.join(ROOT, "shared/steer_core.js"));
const { fleet, pulse, focus, workspaces } = JSON.parse(fs.readFileSync(0, "utf8"));
const ctx = { console, CSS: { escape: (s) => String(s) }, window: { SteerCore: core, addEventListener() {} },
  localStorage: { getItem: () => null, setItem() {} },
  document: { getElementById: () => null, querySelector: () => null, querySelectorAll: () => [] },
  WORKSPACE_LIST: workspaces, pulseTeams: {}, CARD_CODE_RE: /^[A-Z]{1,3}[1-9][0-9]{0,4}$/,
  parkedActionItems: [], waitingItems: [], catchupButtonHtml: () => "", triggerHaptic() {} };
vm.createContext(ctx);
for (const f of ["ui_helpers.js", "deck.js", "system.js", "focus_projects.js", "focus_sheet.js"]) {
  vm.runInContext(fs.readFileSync(path.join(ROOT, "static/js", f), "utf8"), ctx, { filename: f });
}
const data = { fleet, pulse, focus, incident_watch: null };
vm.runInContext(`lastSystemData = ${JSON.stringify(data)}`, ctx);
const html = ctx.renderLiveSegment(data, { fleet: [], machine: [], level: "ok", levelLive: "ok" });
const out = {};
for (const w of workspaces) {
  const at = html.indexOf(`id="sys-team-${w.id}"`);
  const card = at < 0 ? "" : html.slice(at).split('<div class="team-row ')[0];
  const legend = Object.fromEntries([...card.matchAll(/<b>([^<]*)<\/b> (DONE|NOW|NEXT)/g)].map((m) => [m[2], m[1]]));
  const line = (card.match(/focus-line-k">([A-Z ]+)<\/span><span class="focus-line-t">([^<]*)</) || []).slice(1);
  const sheet = ctx.renderFocusSheetHtml(w.id, data);
  out[w.id] = { legend, line, card, sheet, headline: !card.includes("No priority set"), meta: (sheet.match(/<div class="fsh-meta">([^<]*)</) || [])[1],
    heading: (sheet.match(/RUNNING NOW \(([^)]*)\)/) || [])[1] };
}
console.log(JSON.stringify(out));
"""


class PulseToTeamCardTests(unittest.TestCase):
    """A 3x2: each case on every card branch reads the same evidence. Branches: no focus; a saved headline
    (parse_focus_entry -> project_live_focus); a fresh validated project feed with no milestones or blockers
    (validate_projects_feed -> project_live_focus -> project_feed_view)."""
    BRANCHES = ("none", "headline", "feed")

    def _render(self, fleet, db, branch):
        import datetime as dt
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            _patch_teams(stack)
            path = _cards_db(Path(tmp), []) if db else None
            fleet = system_status.normalize_fleet(fleet)
            pulse = system_status.collect_business_pulse(fleet, [], path, repo_path=Path(tmp), now_ts=NOW)
            manual = {t: focus_state.parse_focus_entry({"headline": f"{LABELS[t]} beta", "updated_at": _iso(NOW - 600)})
                      for t in TEAMS} if branch == "headline" else {}
            feed = focus_state.validate_projects_feed({
                "schema": focus_state.PROJECTS_SCHEMA, "source": "collector", "as_of": _iso(NOW - 300),
                "projects": [{"id": "beta", "name": "Beta", "today": {"merged": 0, "proven": 0}, "blockers": []}],
            }, now=dt.datetime.fromtimestamp(NOW, dt.timezone.utc))
            projects = {t: feed for t in TEAMS} if branch == "feed" else None
            focus = system_status.project_live_focus(fleet, manual, TEAMS, now=NOW, projects=projects)
        if branch == "feed":
            self.assertTrue(all(focus[t]["projects"]["state"] == "fresh" for t in TEAMS))
        workspaces = [{"id": t, "label": LABELS[t]} for t in TEAMS]
        res = subprocess.run(["node", "--input-type=module", "-e", _RENDER_PROBE], cwd=ROOT, check=True,
                             input=json.dumps({"fleet": fleet, "pulse": pulse, "focus": focus, "workspaces": workspaces}),
                             capture_output=True, text=True)
        out = json.loads(res.stdout)
        for owner in TEAMS:
            self.assertEqual(out[owner]["headline"], branch == "headline", owner)
        return {r["owner"]: r for r in pulse}, out

    def _unknown_now(self, row, branch):
        self.assertEqual(row["legend"]["NOW"], "?")
        if branch == "feed":
            self.assertIn("No working role verified: unknown, not zero.", row["sheet"])
            self.assertNotIn("Nothing running.", row["sheet"])
        else:
            self.assertEqual(row["heading"], "?")

    @staticmethod
    def _orch(owner, labels=None):
        return {"owner": owner, "name": f"{owner}-orchestrator", "display_label": "Orchestrator",
                "role_kind": "orchestrator", "state": "idle", "state_since_ts": NOW - 7200, "labels": labels or {}}

    def test_quiet_rows_never_read_all_clear_and_a_ready_queue_shows_on_every_branch(self):
        fleet = [self._orch("product", {"biz.queue_ready": 3}), self._orch("shop")]
        for branch in self.BRANCHES:
            with self.subTest(branch=branch):
                pulse, out = self._render(fleet, db=False, branch=branch)
                # (a) studio: no fleet and no desk data.
                self.assertEqual((pulse["studio"]["state"], pulse["studio"]["queue_ready"]), ("quiet", None))
                studio = out["studio"]
                self._unknown_now(studio, branch)
                self.assertEqual(studio["line"], ["QUIET", "nothing observed; not confirmed clear"])
                self.assertTrue(studio["meta"].startswith("Running: unknown · Quiet: nothing observed"), studio["meta"])
                # (b) product: one idle orchestrator reporting biz.queue_ready=3. With a feed NEXT stays its
                # milestones (none); the ready queue is line 4 either way.
                self.assertEqual((pulse["product"]["state"], pulse["product"]["queue_ready"]), ("quiet", 3))
                product = out["product"]
                self.assertEqual((product["legend"]["NOW"], product["legend"]["NEXT"]), ("0", "0" if branch == "feed" else "3"))
                self.assertEqual(product["line"], ["READY", "3 queued, none running"])
                self.assertTrue(product["meta"].startswith("Nothing running · Ready: 3 queued, none running"), product["meta"])
                # Control: shop's one orchestrator is measured idle with nothing queued.
                self.assertEqual(pulse["shop"]["state"], "quiet")
                self.assertEqual(out["shop"]["line"], ["ALL CLEAR", "nothing running or waiting"])
                self.assertEqual(out["shop"]["legend"]["NOW"], "0")
                self.assertTrue(out["shop"]["meta"].startswith("All clear · "), out["shop"]["meta"])
                for owner in ("studio", "product"):
                    text = out[owner]["card"] + out[owner]["sheet"]
                    self.assertNotRegex(text, r"ALL CLEAR|All clear|data-focus-state=\"clear\"", owner)

    def test_caught_up_is_the_affirmative_clear_on_every_branch(self):
        fleet = [self._orch("personal", {"biz.queue_ready": 0})]
        for branch in self.BRANCHES:
            with self.subTest(branch=branch):
                pulse, out = self._render(fleet, db=True, branch=branch)
                self.assertEqual(pulse["personal"]["state"], "caught_up")
                self.assertEqual(out["personal"]["line"], ["ALL CLEAR", "nothing running or waiting"])
                self.assertEqual(out["personal"]["legend"]["NOW"], "0")
                self.assertTrue(out["personal"]["meta"].startswith("All clear · "), out["personal"]["meta"])
                # A readable desk alone does not clear a team that reported nothing.
                self.assertEqual(pulse["studio"]["state"], "quiet")
                self.assertEqual(out["studio"]["line"][0], "QUIET")
                self._unknown_now(out["studio"], branch)


class FleetHealthPriorityTests(unittest.TestCase):
    def test_offline_orchestrator_is_crit_only_for_priority_teams(self):
        with ExitStack() as stack:
            _patch_teams(stack)
            alerts = system_status.fleet_health_alerts([
                {"owner": "product", "name": "product-orchestrator", "state": "offline"},
                {"owner": "studio", "name": "studio-orchestrator", "state": "offline"},
            ])
        self.assertIn(("crit", "Product orchestrator offline"), alerts)
        self.assertIn(("warn", "Studio orchestrator offline"), alerts)


if __name__ == "__main__":
    unittest.main()
