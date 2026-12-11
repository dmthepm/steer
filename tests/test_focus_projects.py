"""Project rows feed (steer-focus-projects.v1): schema, gate write, Live projection, stale/unknown, no feed unchanged."""
from __future__ import annotations

import copy
import datetime as dt
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import desk_d
import focus_state as focus
import inbox_sync
import steer_cli
import system_status

NOW = dt.datetime(2026, 12, 9, 20, 0, tzinfo=dt.timezone.utc)


def sample(**over):
    feed = {
        "schema": focus.PROJECTS_SCHEMA, "source": "tracker collector", "as_of": "2026-12-09T19:50:00Z",
        "projects": [
            {"id": "beta", "name": "Beta launch", "link": "https://tracker.example.com/p/beta", "as_of": "2026-12-09T19:45:00Z",
             "today": {"merged": 3, "proven": 1}, "next": {"name": "Public beta", "date": "2026-12-16", "percent": 63.9},
             "blockers": [{"id": "A-9", "title": "Sandbox keys", "owner": "Finance", "state": "Canceled"}],
             "blockers_total": 3, "tickets": ["a-1", "A-2"]},
            {"id": "billing", "name": "Billing", "unknown": ["today"],
             "next": {"name": "Export", "date": "2026-12-01"}, "tickets": ["A-7"]},
        ],
    }
    feed.update(over)
    return feed


class SchemaTests(unittest.TestCase):
    def test_valid_feed_normalizes_and_keeps_merged_and_proven_apart(self):
        clean = focus.validate_projects_feed(sample(), now=NOW)
        beta = clean["projects"][0]
        self.assertEqual(beta["today"], {"merged": 3, "proven": 1})
        self.assertEqual(beta["next"]["percent"], 63)
        self.assertEqual(beta["tickets"], ["A-1", "A-2"])
        self.assertEqual(clean["unknown"], [])
        self.assertEqual(clean["projects"][1]["unknown"], ["today"])

    def test_invalid_feeds_are_refused(self):
        p = lambda **kw: sample(projects=[{**sample()["projects"][0], **kw}])
        bad = [
            sample(schema="v0"), sample(as_of="2026-12-09T19:50:00"), sample(as_of="2026-12-10T19:50:00Z"),
            sample(source="password=hunter2"), sample(extra=1), sample(unknown=["later"]),
            sample(projects=[{"id": "x", "name": "X"}] * 2), sample(projects=[{"id": str(i), "name": "N"} for i in range(13)]),
            p(link="http://tracker.example.com/p"), p(link="https://user:pw@tracker.example.com/p"),
            p(name="see ~/.local/notes"), p(today={"merged": 1}), p(today={"merged": -1, "proven": 0}),
            p(today={"merged": True, "proven": 0}), p(next={"name": "M", "date": "Dec 16"}), p(next={"name": "M", "percent": 101}),
            p(blockers=[{"id": "A-1", "title": "T"}] * 21), p(blockers_total=0), p(tickets=["not a ticket"]),
            p(id="has space"), p(as_of="2026-12-10T19:50:00Z"), p(colour="red"),
        ]
        for feed in bad:
            with self.subTest(feed=json.dumps(feed)[:160]):
                with self.assertRaises(ValueError):
                    focus.validate_projects_feed(feed, now=NOW)


class StoreAndGateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="steer-projects-test-", dir=Path.home())
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)
        self.owners = sorted(steer_cli.ALL_OWNERS)
        self.owner = steer_cli.LOCAL_OWNER
        self.biz = next(iter(sorted(steer_cli.ALLOWLISTED_BUSINESSES)))

    def cli(self, args, *, user=None, runner=None, stdin=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                rc = steer_cli.main(["focus", *args], override_user=user or steer_cli.OPERATOR_USERNAME,
                                    db_path=self.state / "desk.db", snapshot_base_dir=self.root / "snaps",
                                    runner=runner or subprocess.run)
            except SystemExit as exc:
                rc = exc.code
        return rc, out.getvalue(), err.getvalue()

    def feed_file(self, feed):
        path = self.root / "rows.json"
        path.write_text(json.dumps(feed))
        return str(path)

    def test_operator_write_never_touches_the_headline_and_clear_keeps_peers(self):
        focus.save_focus_entry(self.state, self.owner, {"headline": "Ruled priority"}, allowed_owners=self.owners)
        headline_before = (self.state / "focus.json").read_bytes()
        rc, out, err = self.cli(["projects", "--file", self.feed_file(sample(as_of="2026-12-09T19:50:00Z")), "--send", "--json"])
        self.assertEqual(rc, 0, out + err)
        self.assertEqual((self.state / "focus.json").read_bytes(), headline_before)
        stored = focus.load_projects_state(self.state, allowed_owners=self.owners)
        self.assertEqual(stored[self.owner]["projects"][0]["id"], "beta")
        self.assertIn("received_at", stored[self.owner])
        self.assertEqual((self.state / focus.PROJECTS_FILENAME).stat().st_mode & 0o777, 0o600)
        shown = json.loads(self.cli(["show", "--json"])[1])
        self.assertEqual(shown["owners"][self.owner]["headline"], "Ruled priority")
        self.assertIn(self.owner, shown["projects"])
        focus.save_projects_feed(self.state, self.biz, sample(), allowed_owners=self.owners, now=NOW)
        self.assertEqual(self.cli(["projects", "--clear", "--send", "--json"])[0], 0)
        self.assertEqual(set(focus.load_projects_state(self.state, allowed_owners=self.owners)), {self.biz})
        self.assertEqual((self.state / "focus.json").read_bytes(), headline_before)

    def test_cli_refuses_bad_input_and_dry_run_writes_nothing(self):
        cases = [["projects", "--json"], ["projects", "--clear", "--file", "x", "--json"],
                 ["projects", "--file", str(self.root / "missing.json"), "--json"],
                 ["projects", "--file", self.feed_file(sample(schema="v0")), "--json"]]
        for args in cases:
            with self.subTest(args=args):
                self.assertNotEqual(self.cli(args)[0], 0)
        dup = self.root / "dup.json"
        dup.write_text('{"schema": "a", "schema": "b"}')
        self.assertNotEqual(self.cli(["projects", "--file", str(dup), "--json"])[0], 0)
        rc, out, _ = self.cli(["projects", "--file", self.feed_file(sample()), "--dry-run", "--json"])
        self.assertEqual(rc, 0)
        self.assertTrue(json.loads(out)["dry_run"])
        self.assertFalse((self.state / focus.PROJECTS_FILENAME).exists())

    def test_business_cli_to_gate_to_store_round_trip_and_spoofs_refused(self):
        drops = []
        def runner(argv, **kwargs):
            drops.append(json.loads(Path(argv[argv.index("--file") + 1]).read_text()))
            return SimpleNamespace(returncode=0, stdout="ok", stderr="")
        user = self.biz + "-agent"
        rc, out, err = self.cli(["projects", "--file", self.feed_file(sample()), "--send", "--json"], user=user, runner=runner)
        self.assertEqual(rc, 0, out + err)
        self.assertEqual(set(drops[0]), {"kind", "feed"})
        self.assertEqual(drops[0]["kind"], "focus_projects")
        self.assertEqual(self.cli(["projects", "--owner", self.owner, "--clear", "--send", "--json"], user=user, runner=runner)[0], 1)
        daemon = desk_d.DeskDaemon(self.state / "desk.db", transport=mock.Mock())
        self.addCleanup(daemon.close)
        focus.save_focus_entry(self.state, self.biz, {"headline": "Business priority"}, allowed_owners=self.owners)
        headline_before = (self.state / "focus.json").read_bytes()
        inbox = self.root / "inbox"
        inbox.mkdir(mode=0o700)
        payloads = [drops[0], {"kind": "focus_projects", "feed": drops[0]["feed"], "owner": self.owner},
                    {"kind": "focus_projects", "feed": sample(source="api_key=sk-abcdef0123456789abcdefABCDEF")},
                    {"kind": "focus_projects"}]
        for index, card in enumerate(payloads, 1):
            name = f"{self.biz}-{index:04}"
            directory = inbox / (name + ".d")
            directory.mkdir(mode=0o700)
            raw = json.dumps(card).encode()
            (directory / "card.json").write_bytes(raw)
            env = inbox / (name + ".json")
            env.write_text(json.dumps({"business": self.biz, "from": self.biz + "-orchestrator", "text": "desk-card focus_projects",
                                       "file": {"path": str(directory / "card.json"), "size": len(raw),
                                                "sha256": hashlib.sha256(raw).hexdigest()}}))
            env.chmod(0o600)
        rejected = []
        self.assertEqual(inbox_sync.ingest_business_card_drops(daemon, inbox, rejected_out=rejected), [])
        self.assertEqual(len(rejected), 3)
        self.assertNotIn("sk-abcdef0123456789", json.dumps(rejected))
        stored = focus.load_projects_state(self.state, allowed_owners=self.owners)
        self.assertEqual(set(stored), {self.biz})
        self.assertEqual((self.state / "focus.json").read_bytes(), headline_before)
        self.assertEqual(daemon.conn.execute("SELECT COUNT(*) FROM items").fetchone()[0], 0)

    def test_unsafe_or_corrupt_file_reads_unreadable_not_empty(self):
        path = self.state / focus.PROJECTS_FILENAME
        path.write_text("{not json")
        path.chmod(0o600)
        self.assertIsNone(focus.load_projects_state(self.state, allowed_owners=self.owners))
        path.write_text(json.dumps({"owners": {self.owner: {"schema": "v0"}}}))
        self.assertEqual(focus.load_projects_state(self.state, allowed_owners=self.owners), {self.owner: {"unreadable": True}})
        path.write_text(json.dumps({"owners": {}}))
        path.chmod(0o622)
        self.assertIsNone(focus.load_projects_state(self.state, allowed_owners=self.owners))


def agent(name, *, ticket=None, standing=False, kind="task"):
    meta = {"ticket": ticket} if ticket else ({"standing": True} if standing else None)
    return {"owner": "alpha", "name": name, "display_label": name, "role_kind": kind, "state": "working", "app": "claude",
            "ticket_meta": meta}


class ProjectionTests(unittest.TestCase):
    now = NOW.timestamp()
    fleet = [agent("alpha-lane-a1", ticket="A-1"), agent("alpha-lane-a2", ticket="A-2"), agent("alpha-lane-a7", ticket="A-7"),
             agent("alpha-lane-z9", ticket="Z-9"), agent("alpha-orchestrator", kind="orchestrator"),
             agent("alpha-architect", kind="standing"), agent("alpha-ops", standing=True),
             agent("alpha-lane-loose", kind="standing"), agent("alpha-lane-other")]
    owed = {"alpha": {"queued": [{"title": "Oldest owed", "code": "AL1"}], "shipped": [{"title": "Proof close", "code": "AL2"}]}}
    manual = {"alpha": {"headline": "Ruled priority", "updated_at": "2026-12-09T19:00:00Z",
                        "queued": [{"title": "Hand next"}], "shipped": [{"title": "Hand shipped"}]}}

    def project(self, feed, *, owed=None, manual=None):
        clean = focus.validate_projects_feed(feed, now=NOW) if isinstance(feed, dict) and "schema" in feed else feed
        return system_status.project_live_focus(self.fleet, copy.deepcopy(manual or self.manual), {"alpha"}, now=self.now,
                                                owed=owed if owed is not None else self.owed,
                                                projects=None if feed is None else {"alpha": clean})["alpha"]

    def test_fresh_feed_groups_now_by_ticket_and_flags_overdue(self):
        entry = self.project(sample())
        view = entry["projects"]
        self.assertEqual(view["state"], "fresh")
        self.assertTrue(view["priority_set"])
        self.assertEqual(view["as_of"], "2026-12-09T19:45:00Z", "the oldest project row sets the feed's as-of")
        groups = {(g["group"], g["name"]): g["count"] for g in view["now"]}
        self.assertEqual(groups, {("project", "Beta launch"): 2, ("project", "Billing"): 1, ("other", "no project"): 1,
                                  ("standing", "standing"): 3, ("untracked", "untracked"): 2})
        self.assertEqual([g["group"] for g in view["now"]], ["project", "project", "other", "standing", "untracked"])
        beta, billing = view["rows"]
        self.assertEqual(beta["today"], {"merged": 3, "proven": 1})
        self.assertEqual(beta["blockers_total"], 3)
        self.assertTrue(billing["next"]["overdue"])
        self.assertNotIn("overdue", beta["next"])
        self.assertEqual(billing["unknown"], ["today"])
        self.assertNotIn("today", billing)

    def test_feed_stops_owed_and_proof_closes_standing_in_for_next_and_done(self):
        entry = self.project(sample())
        self.assertEqual(entry["queued"], [{"title": "Hand next"}])
        self.assertEqual(entry["shipped"], [{"title": "Hand shipped"}])
        self.assertEqual(entry["headline"], "Ruled priority")

    def test_no_feed_is_unchanged(self):
        with_none = self.project(None)
        without = system_status.project_live_focus(self.fleet, copy.deepcopy(self.manual), {"alpha"}, now=self.now,
                                                   owed=self.owed)["alpha"]
        self.assertEqual(with_none, without)
        self.assertNotIn("projects", without)
        self.assertEqual(without["queued"][0]["title"], "Oldest owed")
        self.assertEqual(without["shipped"][0]["title"], "Proof close")

    def test_stale_and_unreadable_feeds_drop_facts_but_keep_names_and_now(self):
        stale = self.project(sample(as_of="2026-12-09T17:00:00Z"))["projects"]
        self.assertEqual(stale["state"], "stale")
        self.assertEqual(stale["age_seconds"], 3 * 3600)
        for row in stale["rows"]:
            self.assertFalse({"today", "next", "blockers", "unknown"} & row.keys())
        self.assertEqual(sum(g["count"] for g in stale["now"]), len(self.fleet))
        unreadable = self.project({"unreadable": True})["projects"]
        self.assertEqual((unreadable["state"], unreadable["rows"]), ("unreadable", []))
        self.assertNotIn("as_of", unreadable)

    def test_feed_without_a_headline_says_priority_not_set(self):
        entry = system_status.project_live_focus([], {}, {"alpha"}, now=self.now, owed=None,
                                                 projects={"alpha": focus.validate_projects_feed(sample(), now=NOW)})["alpha"]
        self.assertFalse(entry["projects"]["priority_set"])
        self.assertEqual(entry["projects"]["now"], [])

    def test_collect_snapshot_reads_the_store_and_marks_a_corrupt_file_unreadable(self):
        tmp = tempfile.TemporaryDirectory(prefix="steer-projects-snap-", dir=Path.home())
        self.addCleanup(tmp.cleanup)
        state = Path(tmp.name)
        state.chmod(0o700)
        owner = next(iter(system_status._WORKSPACES_BY_ID))
        focus.save_focus_entry(state, owner, {"headline": "Priority"}, allowed_owners=[owner])
        focus.save_projects_feed(state, owner, sample(as_of=dt.datetime.now(dt.timezone.utc).isoformat(), projects=[]),
                                 allowed_owners=[owner])
        snap = system_status.collect_snapshot(db_path=state / "desk.db", force=True, probe_agents=False)
        self.assertEqual(snap["focus"][owner]["projects"]["state"], "fresh")
        (state / focus.PROJECTS_FILENAME).write_text("{")
        snap = system_status.collect_snapshot(db_path=state / "desk.db", force=True, probe_agents=False)
        self.assertEqual(snap["focus"][owner]["projects"]["state"], "unreadable")


if __name__ == "__main__":
    unittest.main()
