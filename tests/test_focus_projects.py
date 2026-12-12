"""Project rows feed (steer-focus-projects.v1): schema, gate write, Live projection, stale/unknown, no feed unchanged."""
from __future__ import annotations

import copy
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import pwd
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


def fresh_sample(**over):
    """sample() stamped now, every project row included, so it reads fresh."""
    stamp = dt.datetime.now(dt.timezone.utc).isoformat()
    feed = sample(as_of=stamp, **over)
    for row in feed["projects"]:
        row.pop("as_of", None)
    return feed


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
        self.assertEqual((self.state / focus.PROJECTS_DIRNAME / f"{self.owner}.json").stat().st_mode & 0o777, 0o600)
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
                 ["projects", "--file", self.feed_file(sample(schema="v0")), "--json"],
                 ["projects", "--file", self.feed_file({**sample(), "headline": "Hijack"}), "--send", "--json"]]
        for args in cases:
            with self.subTest(args=args):
                self.assertNotEqual(self.cli(args)[0], 0)
        dup = self.root / "dup.json"
        dup.write_text('{"schema": "a", "schema": "b"}')
        self.assertNotEqual(self.cli(["projects", "--file", str(dup), "--json"])[0], 0)
        rc, out, _ = self.cli(["projects", "--file", self.feed_file(sample()), "--dry-run", "--json"])
        self.assertEqual(rc, 0)
        self.assertTrue(json.loads(out)["dry_run"])
        self.assertFalse((self.state / focus.PROJECTS_DIRNAME).exists())

    # ---- Security finding 1: a plain workspace-account process publishes without the gate ----

    def export_source(self, owner=None, user=None):
        export_dir = self.root / "to-biz"
        export_dir.mkdir(mode=0o750, exist_ok=True)
        return export_dir, {"owner": owner or self.biz, "snapshot": str(export_dir / "routines.json"),
                            "snapshot_user": user or pwd.getpwuid(os.getuid()).pw_name}

    def test_unattended_plain_process_publishes_through_its_export_and_never_the_gate(self):
        export_dir, source = self.export_source()
        rows = self.feed_file(fresh_sample())
        focus.save_focus_entry(self.state, self.biz, {"headline": "Ruled priority"}, allowed_owners=self.owners)
        headline_before = (self.state / "focus.json").read_bytes()
        # A scheduled collector: no agent ancestor, no hc terminal, an empty environment, its own session, and a
        # gate command that always fails. Only the workspace account identity is the business's.
        script = ("import sys\nsys.path.insert(0, " + repr(str(ROOT)) + ")\nimport steer_cli\n"
                  "steer_cli._RT_CFG['routines'] = [" + repr(source) + "]\n"
                  "sys.exit(steer_cli.main(sys.argv[1:], override_user=" + repr(self.biz + "-agent") + ", gate_cmd='/bin/false'))\n")
        proc = subprocess.run([sys.executable, "-I", "-c", script, "focus", "projects", "--file", rows, "--send", "--json"],
                              cwd=ROOT, env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ROOT), "HOME": str(Path.home()),
                                             "STEER_TEST_ISOLATION": "1"},
                              capture_output=True, text=True, timeout=60, start_new_session=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["delivery"], {"sent": True, "transport": "export"})
        export = export_dir / focus.PROJECTS_EXPORT_FILENAME
        self.assertEqual(export.stat().st_mode & 0o777, 0o640)
        self.assertEqual(json.loads(export.read_text())["owner"], self.biz)
        with mock.patch.dict(system_status._RT_CFG, {"routines": [source]}), \
             mock.patch.object(system_status, "_WORKSPACES_BY_ID", {self.biz: {"id": self.biz}}):
            snap = system_status.collect_snapshot(db_path=self.state / "desk.db", force=True, probe_agents=False)
        self.assertEqual(snap["focus"][self.biz]["projects"]["state"], "fresh")
        self.assertEqual(snap["focus"][self.biz]["headline"], "Ruled priority")
        self.assertEqual((self.state / "focus.json").read_bytes(), headline_before, "the export can never touch a headline")
        with mock.patch.dict(steer_cli._RT_CFG, {"routines": [source]}):
            self.assertEqual(self.cli(["projects", "--clear", "--send", "--json"], user=self.biz + "-agent")[0], 0)
        self.assertFalse(export.exists())

    def test_export_refuses_another_owner_a_foreign_account_and_a_headline(self):
        export_dir, source = self.export_source()
        user = self.biz + "-agent"
        with mock.patch.dict(steer_cli._RT_CFG, {"routines": [source]}):
            for args in (["projects", "--owner", self.owner, "--file", self.feed_file(sample()), "--send", "--json"],
                         ["projects", "--file", self.feed_file({**sample(), "headline": "Hijack"}), "--send", "--json"]):
                self.assertEqual(self.cli(args, user=user)[0], 1)
        self.assertFalse((export_dir / focus.PROJECTS_EXPORT_FILENAME).exists())
        with mock.patch.dict(steer_cli._RT_CFG, {"routines": []}):
            self.assertEqual(self.cli(["projects", "--file", self.feed_file(sample()), "--send", "--json"], user=user)[0], 1)
        export = export_dir / focus.PROJECTS_EXPORT_FILENAME
        focus.write_projects_export(str(export), self.owner, sample(), now=NOW)  # names another workspace
        self.assertEqual(focus.read_projects_export(str(export), self.biz, os.getuid()), focus.UNREADABLE)
        focus.write_projects_export(str(export), self.biz, sample(), now=NOW)
        self.assertEqual(focus.read_projects_export(str(export), self.biz, os.getuid())["projects"][0]["id"], "beta")
        self.assertEqual(focus.read_projects_export(str(export), self.biz, os.getuid() + 1), focus.UNREADABLE,
                         "a file in an export directory another account owns is never read as this workspace's")
        loaded = focus.load_projects_exports([{**source, "owner": self.owner}], allowed_owners=self.owners)
        self.assertEqual(loaded, {self.owner: focus.UNREADABLE})
        export.chmod(0o660)
        self.assertEqual(focus.read_projects_export(str(export), self.biz, os.getuid()), focus.UNREADABLE)
        export.unlink()
        self.assertIsNone(focus.read_projects_export(str(export), self.biz, os.getuid()))

    def test_gate_drops_of_project_rows_bounce_and_never_stall_the_queue(self):
        daemon = desk_d.DeskDaemon(self.state / "desk.db", transport=mock.Mock())
        self.addCleanup(daemon.close)
        inbox = self.root / "inbox"
        inbox.mkdir(mode=0o700)
        payloads = [{"kind": "focus_projects", "feed": sample(as_of="9999-12-31T23:59:59-23:59")},
                    {"kind": "focus_projects", "feed": sample()},
                    {"kind": "focus_set", "entry": {"headline": "Next drop still ingests"}}]
        for index, card in enumerate(payloads, 1):
            name = f"{self.biz}-{index:04}"
            directory = inbox / (name + ".d")
            directory.mkdir(mode=0o700)
            raw = json.dumps(card).encode()
            (directory / "card.json").write_bytes(raw)
            env = inbox / (name + ".json")
            env.write_text(json.dumps({"business": self.biz, "from": self.biz + "-orchestrator", "text": "desk-card focus",
                                       "file": {"path": str(directory / "card.json"), "size": len(raw),
                                                "sha256": hashlib.sha256(raw).hexdigest()}}))
            env.chmod(0o600)
        rejected = []
        self.assertEqual(inbox_sync.ingest_business_card_drops(daemon, inbox, rejected_out=rejected), [])
        self.assertEqual([r["reason"] for r in rejected], ["rejected:focus-projects-export"] * 2)
        self.assertEqual(focus.load_focus_state(self.state, allowed_owners=self.owners)[self.biz]["headline"],
                         "Next drop still ingests")
        self.assertEqual(focus.load_projects_state(self.state, allowed_owners=self.owners), {})
        self.assertEqual(daemon.conn.execute("SELECT COUNT(*) FROM items").fetchone()[0], 0)

    # ---- Security finding 3: a corrupt feed keeps its owner visible; an absent one stays legacy ----

    def test_corrupt_local_feed_stays_visible_as_unreadable_per_owner(self):
        focus.save_projects_feed(self.state, self.biz, sample(), allowed_owners=self.owners, now=NOW)
        path = self.state / focus.PROJECTS_DIRNAME / f"{self.biz}.json"
        path.write_text("{not json")
        self.assertEqual(focus.load_projects_state(self.state, allowed_owners=self.owners), {self.biz: focus.UNREADABLE})
        path.write_text(json.dumps({"schema": "v0"}))
        self.assertEqual(focus.load_projects_state(self.state, allowed_owners=self.owners), {self.biz: focus.UNREADABLE})
        path.chmod(0o622)
        self.assertEqual(focus.load_projects_state(self.state, allowed_owners=self.owners), {self.biz: focus.UNREADABLE})
        (self.state / focus.PROJECTS_DIRNAME).chmod(0o755)
        self.assertEqual(set(focus.load_projects_state(self.state, allowed_owners=self.owners)), set(self.owners),
                         "an untrusted store hides nothing: every owner reads unreadable")

    def test_collect_snapshot_keeps_a_headline_less_feed_owner_on_the_project_rail_when_corrupt(self):
        owner = next(iter(system_status._WORKSPACES_BY_ID))
        snap = lambda: system_status.collect_snapshot(db_path=self.state / "desk.db", force=True, probe_agents=False)
        with mock.patch.dict(system_status._RT_CFG, {"routines": []}):
            self.assertNotIn("projects", snap()["focus"].get(owner, {}), "no feed: the legacy rail")
            focus.save_projects_feed(self.state, owner, fresh_sample(), allowed_owners=[owner])
            self.assertEqual(snap()["focus"][owner]["projects"]["state"], "fresh")
            (self.state / focus.PROJECTS_DIRNAME / f"{owner}.json").write_text("{")
            view = snap()["focus"][owner]
            self.assertEqual(view["projects"]["state"], "unreadable")
            self.assertFalse(view["projects"]["priority_set"])


# ---- Security round 2: readback checks ----

class ReadbackTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="steer-projects-readback-", dir=Path.home())
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)
        self.owners = sorted(steer_cli.ALL_OWNERS)
        self.biz = next(iter(sorted(steer_cli.ALLOWLISTED_BUSINESSES)))
        self.export_dir = self.root / "to-biz"
        self.export_dir.mkdir(mode=0o750)
        self.source = {"owner": self.biz, "snapshot": str(self.export_dir / "routines.json"),
                       "snapshot_user": pwd.getpwuid(os.getuid()).pw_name}
        self.export = self.export_dir / focus.PROJECTS_EXPORT_FILENAME

    def write_direct(self, doc):
        """A publisher writing the export by hand, without Steer's CLI or its validation."""
        self.export.write_text(json.dumps(doc))
        self.export.chmod(0o640)

    def test_1_a_far_future_export_written_by_hand_never_reads_fresh(self):
        now = dt.datetime.now(dt.timezone.utc)
        future_feed = {"owner": self.biz, **sample(as_of="2099-01-01T00:00:00Z")}
        future_row = {"owner": self.biz, **sample(as_of=now.isoformat())}
        future_row["projects"][0]["as_of"] = "2099-01-01T00:00:00Z"
        for doc in (future_feed, future_row):
            self.write_direct(doc)
            self.assertEqual(focus.read_projects_export(str(self.export), self.biz, os.getuid()), focus.UNREADABLE)
        with mock.patch.dict(system_status._RT_CFG, {"routines": [self.source]}), \
             mock.patch.object(system_status, "_WORKSPACES_BY_ID", {self.biz: {"id": self.biz}}):
            view = system_status.collect_snapshot(db_path=self.state / "desk.db", force=True, probe_agents=False)["focus"][self.biz]["projects"]
        self.assertEqual(view["state"], "unreadable")
        self.assertNotIn("age_seconds", view)
        self.assertTrue(all("today" not in row for row in view["rows"]))
        # Within the five-minute allowance a clock a little ahead still reads.
        self.write_direct({"owner": self.biz, **sample(as_of=(now + dt.timedelta(minutes=4)).isoformat(), projects=[])})
        self.assertEqual(focus.read_projects_export(str(self.export), self.biz, os.getuid())["projects"], [])
        # The operator's own store is read back against the same clock.
        focus.save_projects_feed(self.state, self.biz, sample(), allowed_owners=self.owners, now=NOW)
        stored = self.state / focus.PROJECTS_DIRNAME / f"{self.biz}.json"
        stored.write_text(json.dumps(sample(as_of="2099-01-01T00:00:00Z")))
        self.assertEqual(focus.load_projects_state(self.state, allowed_owners=self.owners), {self.biz: focus.UNREADABLE})
        view = system_status.project_feed_view({"as_of": "2099-01-01T00:00:00Z", "projects": []}, [],
                                               priority_set=False, now=now.timestamp())
        self.assertEqual(view["state"], "unreadable")

    def test_2_a_projects_override_is_refused_loudly_and_the_snapshot_is_never_replaced(self):
        import steer_config
        with self.assertRaisesRegex(ValueError, r"projects is not supported"):
            steer_config._validate_routine_sources([{**self.source, "projects": "/elsewhere/rows.json"}])
        with self.assertRaisesRegex(ValueError, r"cannot be named focus-projects.json"):
            steer_config._validate_routine_sources([{**self.source, "snapshot": str(self.export)}])
        self.assertIsNone(focus.projects_export_path({**self.source, "snapshot": str(self.export)}))
        self.assertEqual(steer_config._validate_routine_sources([self.source])[0], self.source)
        snapshot = self.export_dir / "routines.json"
        snapshot.write_text('{"schema_version": 1}')
        before = snapshot.read_bytes()
        path = focus.projects_export_path(self.source)
        self.assertEqual(path, str(self.export))
        focus.write_projects_export(path, self.biz, sample(), now=NOW)
        focus.clear_projects_export(path)
        self.assertEqual(snapshot.read_bytes(), before)
        self.assertFalse(self.export.exists())

    def test_3_operator_show_reads_the_same_source_as_the_rail(self):
        focus.write_projects_export(str(self.export), self.biz, fresh_sample())
        out = io.StringIO()
        with mock.patch.dict(steer_cli._RT_CFG, {"routines": [self.source]}), redirect_stdout(out), redirect_stderr(io.StringIO()):
            rc = steer_cli.main(["focus", "show", "--owner", self.biz, "--json"], override_user=steer_cli.OPERATOR_USERNAME,
                                db_path=self.state / "desk.db", snapshot_base_dir=self.root / "snaps")
        self.assertEqual(rc, 0)
        shown = json.loads(out.getvalue())["projects"]
        with mock.patch.dict(system_status._RT_CFG, {"routines": [self.source]}):
            rail = focus.load_all_projects(self.state, system_status._RT_CFG["routines"], allowed_owners=self.owners)
        self.assertEqual(set(shown), {self.biz})
        self.assertEqual(shown[self.biz], rail[self.biz])
        self.assertEqual(shown[self.biz]["projects"][0]["id"], "beta")

    def test_4_an_uninspectable_state_root_reads_unreadable_and_only_a_missing_one_absent(self):
        self.assertEqual(focus.load_projects_state(self.root / "missing", allowed_owners=self.owners), {})
        focus.save_projects_feed(self.state, self.biz, sample(), allowed_owners=self.owners, now=NOW)
        link = self.root / "state-link"
        link.symlink_to(self.state, target_is_directory=True)
        self.assertEqual(focus.load_projects_state(link, allowed_owners=self.owners),
                         {owner: focus.UNREADABLE for owner in self.owners})
        not_dir = self.root / "a-file"
        not_dir.write_text("x")
        self.assertEqual(set(focus.load_projects_state(not_dir, allowed_owners=self.owners)), set(self.owners))
        if os.getuid() != 0:
            self.state.chmod(0o000)
            self.addCleanup(self.state.chmod, 0o700)
            self.assertEqual(focus.load_projects_state(self.state, allowed_owners=self.owners),
                             {owner: focus.UNREADABLE for owner in self.owners})


# ---- Security finding 4: unrepresentable instants are refused at validation, never later ----

class OverflowTests(unittest.TestCase):
    def test_extreme_times_and_dates_are_refused_as_value_errors(self):
        p = lambda **kw: sample(projects=[{**sample()["projects"][0], **kw}])
        for feed in (sample(as_of="9999-12-31T23:59:59-23:59"), sample(as_of="0001-01-01T00:00:00+23:59"),
                     sample(as_of="1999-12-31T23:59:59Z"), p(as_of="9999-12-31T23:59:59-23:59"),
                     p(next={"name": "M", "date": "9999-12-31"}), p(next={"name": "M", "date": "0001-01-01"}),
                     sample(received_at="9999-12-31T23:59:59-23:59")):
            with self.subTest(feed=json.dumps(feed)[:120]):
                with self.assertRaises(ValueError):
                    focus.validate_projects_feed(feed, now=NOW)
        self.assertIsNone(focus.parse_feed_time("9999-12-31T23:59:59-23:59"))

    def test_an_extreme_stored_or_exported_feed_reads_unreadable_without_raising(self):
        raw = json.dumps({**sample(), "as_of": "9999-12-31T23:59:59-23:59"}).encode()
        self.assertEqual(focus._stored_feed(raw), focus.UNREADABLE)
        view = system_status.project_feed_view({"as_of": "9999-12-31T23:59:59-23:59", "projects": []}, [],
                                               priority_set=False, now=NOW.timestamp())
        self.assertEqual(view["state"], "unreadable")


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

    def test_unknown_is_authoritative_so_no_unknown_fact_reaches_the_page(self):
        rows = [{**sample()["projects"][1], "unknown": ["next", "today", "blocked"], "today": {"merged": 0, "proven": 0},
                 "blockers": [], "blockers_total": 0}]
        view = self.project(sample(projects=rows, unknown=[]))["projects"]
        self.assertEqual(view["rows"][0]["unknown"], ["today", "next", "blocked"])
        self.assertFalse({"today", "next", "blockers", "blockers_total"} & view["rows"][0].keys(),
                         "an overdue milestone or a zero beside 'unknown' is dropped, never shown")
        view = self.project(sample(unknown=["next"]))["projects"]
        self.assertTrue(all("next" not in row and "next" in row["unknown"] for row in view["rows"]))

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


if __name__ == "__main__":
    unittest.main()
