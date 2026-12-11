#!/usr/bin/env python3
"""A follow-up card keeps its thread's tracker project link, on the local route and through the gate import."""
from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import desk_d
import inbox_sync
import steer_cli
import steer_config
import steer_validate

PROJECT = {"label": "Onboarding flow", "url": "https://linear.app/acme/project/onboarding-flow-7c3d", "kind": "project"}
ISSUE = {"label": "ENG-214", "url": "https://linear.app/acme/issue/ENG-214", "kind": "issue"}
OTHER_PROJECT = {"label": "Search", "url": "https://linear.app/acme/project/search-9f8e", "kind": "project"}


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "desk.db"
        self.desk = desk_d.DeskDaemon(self.db_path)
        self.addCleanup(self.desk.close)

    def links(self, code):
        with closing(sqlite3.connect(self.db_path)) as conn:
            return json.loads(conn.execute("SELECT links_json FROM items WHERE code = ?", (code,)).fetchone()[0])

    def card(self, **kw):
        base = {"owner": "product", "kind": "notice", "subject": "Onboarding preview status", "body": "Nothing moved yet."}
        base.update(kw)
        return self.desk.create_item(**base)["code"]

    def gate(self, card, n=1):
        inbox = Path(self.tmp.name) / f"inbox{n}"
        inbox.mkdir(mode=0o700)
        payload = json.dumps(card).encode()
        d = inbox / f"product-{n}.d"
        d.mkdir(mode=0o700)
        (d / "steer-card.json").write_bytes(payload)
        (inbox / f"product-{n}.json").write_text(json.dumps({
            "id": f"product-{n}", "business": "product", "from": "product-lead", "text": "desk-card",
            "file": {"path": str(d / "steer-card.json"), "size": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}}))
        rejected = []
        with mock.patch.object(self.desk.transport, "deliver"):
            created = inbox_sync.ingest_business_card_drops(self.desk, inbox, rejected_out=rejected)
        return created, rejected


    def enrichment(self, cached):
        cfg = copy.deepcopy(steer_config.get_config())
        ws = [w for w in cfg["workspaces"] if w["id"] == "product"]
        self.assertEqual(len(ws), 1)
        ws[0]["enrichment"] = {"issue_prefix": "ENG", "linear_base_url": "https://linear.app/acme/issue"}
        cache = Path(self.tmp.name) / "workspace-projects.json"
        cache.write_text(json.dumps({"ENG-214": cached}))
        return (mock.patch.object(steer_config, "get_config", side_effect=lambda **kw: cfg),
                mock.patch.object(inbox_sync, "DEFAULT_WORKSPACE_PROJECTS_CACHE", cache))


class FollowupProjectLinkTests(_Base):
    def test_explicit_follow_up_inherits_the_parent_project_link_and_keeps_its_own_issue(self):
        parent = self.card(kind="question", subject="Onboarding plan", body="Pick one.", links=[PROJECT],
                           options=[{"key": "A", "label": "Preview"}, {"key": "B", "label": "Wait"}], topic_key="onboarding:plan")
        bare = self.card(parent_code=parent)
        self.assertEqual(self.links(bare), [PROJECT])
        with_issue = self.card(parent_code=parent, subject="Billing walk", links=[ISSUE])
        self.assertEqual(self.links(with_issue), [PROJECT, ISSUE])

    def test_a_card_with_its_own_project_link_is_left_alone(self):
        parent = self.card(subject="Onboarding plan", links=[PROJECT])
        child = self.card(parent_code=parent, subject="Search follow-up", links=[OTHER_PROJECT])
        self.assertEqual(self.links(child), [OTHER_PROJECT])

    def test_issue_and_plain_links_are_not_inherited(self):
        parent = self.card(subject="Onboarding plan", links=[ISSUE, {"label": "Doc", "url": "https://example.com/doc", "kind": "link"}])
        child = self.card(parent_code=parent)
        self.assertEqual(self.links(child), [])

    def test_a_topic_refresh_in_place_keeps_the_live_card_project_link(self):
        first = self.card(topic_key="onboarding:status", links=[PROJECT, ISSUE])
        again = self.card(topic_key="onboarding:status", body="Still waiting on a lane slot.")
        self.assertEqual(again, first)   # pure notice refresh: same card, updated in place
        self.assertEqual(self.links(first), [PROJECT])

    def test_topic_threaded_follow_up_inherits_after_the_parent_was_answered(self):
        parent = self.card(kind="question", subject="Onboarding plan", body="Pick one.", links=[PROJECT],
                           options=[{"key": "A", "label": "Preview"}, {"key": "B", "label": "Wait"}], topic_key="onboarding:plan")
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("UPDATE items SET status = 'answered', reply_text = 'A' WHERE code = ?", (parent,))
            conn.commit()
        child = self.card(topic_key="onboarding:plan", subject="Preview started")
        with closing(sqlite3.connect(self.db_path)) as conn:
            self.assertEqual(conn.execute("SELECT parent_code FROM items WHERE code = ?", (child,)).fetchone()[0], parent)
        self.assertEqual(self.links(child), [PROJECT])

    def test_another_workspace_parent_gives_nothing(self):
        theirs = self.desk.create_item(owner="ops", kind="notice", subject="Ops plan", body="Done.", links=[PROJECT])["code"]
        child = self.card(parent_code=theirs)
        self.assertEqual(self.links(child), [])

    def test_inherited_links_are_screened_again(self):
        parent = self.card(subject="Onboarding plan")
        bad = [{"label": "Leaky", "url": "https://linear.app/acme/project/x?token=abcdefghijklmnop", "kind": "project"},
               {"label": "Shared", "url": "https://steer.example/v/abcdefghijklmnopqrstuvwxyz012345", "kind": "project"}]
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("UPDATE items SET links_json = ? WHERE code = ?", (json.dumps(bad + [PROJECT]), parent))
            conn.commit()
        child = self.card(parent_code=parent)
        self.assertEqual(self.links(child), [PROJECT])
        self.assertEqual(desk_d.inherit_project_links([], [PROJECT, OTHER_PROJECT, {**PROJECT, "url": PROJECT["url"] + "-3"}]),
                         [PROJECT, OTHER_PROJECT])   # at most two

    def test_the_gate_threads_the_project_link_instead_of_bouncing_the_follow_up(self):
        parent = self.card(subject="Onboarding plan", links=[PROJECT], topic_key="onboarding:plan")
        follow = {"kind": "notice", "subject": "Onboarding preview: milestone M2 slips a day",
                  "body": "The Billing walk moves to tomorrow.", "parent_code": parent, "links": [ISSUE]}
        created, rejected = self.gate(follow)
        self.assertEqual((len(created), rejected), (1, []))
        with closing(sqlite3.connect(self.db_path)) as conn:
            code = conn.execute("SELECT code FROM items ORDER BY id DESC LIMIT 1").fetchone()[0]
        self.assertEqual(self.links(code), [PROJECT, ISSUE])
        # With no thread to inherit from, the same card still bounces for its missing project link.
        orphan = {**follow, "parent_code": None, "topic_key": "onboarding:other"}
        created, rejected = self.gate(orphan, 2)
        self.assertEqual(len(created), 0)
        self.assertTrue(any("missing-project-link" in str(r) for r in rejected), rejected)


class GateAndDirectAgreeTests(_Base):
    """One source of truth, resolved in the write, for both routes."""

    def other_desk(self):
        db = Path(self.tmp.name) / "desk2.db"
        desk = desk_d.DeskDaemon(db)
        self.addCleanup(desk.close)
        return desk, db

    def seed(self, desk):
        onboarding = desk.create_item(owner="product", kind="notice", subject="Onboarding status", body="Moving.",
                                    links=[PROJECT], topic_key="onboarding:status")["code"]
        search = desk.create_item(owner="product", kind="notice", subject="Search plan", body="Done.",
                                    links=[OTHER_PROJECT])["code"]
        return onboarding, search

    def test_same_payload_same_links_on_both_routes(self):
        onboarding, search = self.seed(self.desk)
        payload = {"kind": "notice", "subject": "Onboarding status", "body": "Still waiting on a lane slot.",
                   "topic_key": "onboarding:status", "parent_code": search}
        created, rejected = self.gate(payload)
        self.assertEqual((len(created), rejected), (1, []))
        self.assertEqual(created[0]["code"], onboarding)          # an in-place refresh of the live topic card
        self.assertEqual(self.links(onboarding), [PROJECT])       # the card it refreshes is the source, not Search
        desk2, db2 = self.other_desk()
        s2, c2 = self.seed(desk2)
        direct = desk2.create_item(owner="product", kind="notice", subject=payload["subject"], body=payload["body"],
                                   topic_key="onboarding:status", parent_code=c2)["code"]
        with closing(sqlite3.connect(db2)) as conn:
            self.assertEqual(json.loads(conn.execute("SELECT links_json FROM items WHERE code = ?", (direct,)).fetchone()[0]), [PROJECT])

    def test_subject_inferred_parent_is_threaded_on_both_routes(self):
        parent = self.card(subject="Onboarding plan", links=[PROJECT])
        follow = {"kind": "notice", "subject": f"{parent} update: milestone M2 slips a day",
                  "body": "The Billing walk moves to tomorrow.", "links": [ISSUE]}
        created, rejected = self.gate(follow)
        self.assertEqual((len(created), rejected), (1, []))
        self.assertEqual(self.links(created[0]["code"]), [PROJECT, ISSUE])
        direct = self.card(subject=follow["subject"], body=follow["body"], links=[ISSUE])
        self.assertEqual(self.links(direct), [PROJECT, ISSUE])

    def test_the_parent_is_read_inside_the_write(self):
        parent = self.card(subject="Onboarding plan", links=[PROJECT], topic_key="onboarding:plan")
        original = desk_d.DeskDaemon.create_item

        def moved_then_write(desk_self, **kw):
            with closing(sqlite3.connect(self.db_path)) as conn:   # the parent changes after the gate looked
                conn.execute("UPDATE items SET links_json = ? WHERE code = ?", (json.dumps([OTHER_PROJECT]), parent))
                conn.commit()
            return original(desk_self, **kw)

        follow = {"kind": "notice", "subject": "Search moved: milestone M2", "body": "Now under Search.",
                  "parent_code": parent, "links": [ISSUE]}
        with mock.patch.object(desk_d.DeskDaemon, "create_item", moved_then_write):
            created, rejected = self.gate(follow)
        self.assertEqual((len(created), rejected), (1, []))
        self.assertEqual(self.links(created[0]["code"]), [OTHER_PROJECT, ISSUE])

    def test_a_parent_losing_its_project_in_the_race_bounces_without_writing(self):
        parent = self.card(subject="Onboarding plan", links=[PROJECT])
        original = desk_d.DeskDaemon.create_item

        def dropped_then_write(desk_self, **kw):
            with closing(sqlite3.connect(self.db_path)) as conn:
                conn.execute("UPDATE items SET links_json = '[]' WHERE code = ?", (parent,))
                conn.commit()
            return original(desk_self, **kw)

        follow = {"kind": "notice", "subject": "Onboarding: milestone M2 slips", "body": "A day late.",
                  "parent_code": parent, "links": [ISSUE]}
        before = len(self.all_codes())
        with mock.patch.object(desk_d.DeskDaemon, "create_item", dropped_then_write):
            created, rejected = self.gate(follow)
        self.assertEqual(len(created), 0)
        self.assertTrue(any("preflight:missing-project-link" in str(r) for r in rejected), rejected)
        self.assertEqual(len(self.all_codes()), before)   # rolled back: nothing written

    def all_codes(self):
        with closing(sqlite3.connect(self.db_path)) as conn:
            return [r[0] for r in conn.execute("SELECT code FROM items")]


class ClassificationAndScreeningTests(_Base):
    def test_project_is_read_from_the_parsed_path_only(self):
        sneaky = {"label": "ENG-9", "url": "https://linear.app/acme/issue/ENG-9?return=/project/demo#/project/x"}
        unkinded_project = {"label": "Onboarding", "url": "https://linear.app/acme/project/onboarding-7c3d"}
        self.assertFalse(desk_d.is_project_link(sneaky))
        self.assertTrue(steer_validate.is_issue_link(sneaky))
        self.assertTrue(desk_d.is_project_link(unkinded_project))
        parent = self.card(subject="Onboarding plan", links=[sneaky])
        self.assertEqual(self.links(self.card(parent_code=parent)), [])
        # The gate's rule reads the same classifier: the query does not count as a project link.
        self.assertTrue(steer_validate.missing_linear_project_link("Milestone M2", "", "", [sneaky]))
        follow = {"kind": "notice", "subject": "Onboarding: milestone M2 slips", "body": "A day late.",
                  "parent_code": parent, "links": [sneaky]}
        created, rejected = self.gate(follow)
        self.assertEqual(len(created), 0)
        self.assertTrue(any("missing-project-link" in str(r) for r in rejected), rejected)

    def test_the_whole_inherited_label_is_screened_before_clipping(self):
        legacy_label = "Onboarding flow project board for the spring release " + ("x" * 30) + " api_key=abcd1234efgh5678ijkl"
        self.assertGreater(len(legacy_label), 100)
        self.assertIsNone(desk_d.credential_like_with_urls(legacy_label[:80]))   # clipped text alone looks clean
        parent = self.card(subject="Onboarding plan")
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("UPDATE items SET links_json = ? WHERE code = ?",
                         (json.dumps([{**PROJECT, "label": legacy_label}]), parent))
            conn.commit()
        self.assertEqual(self.links(self.card(parent_code=parent)), [])
        long_clean = "Onboarding flow " + "y" * 120
        self.assertEqual(desk_d.inherit_project_links([], [{**PROJECT, "label": long_clean}])[0]["label"], long_clean[:80])


class CliLinksAndCacheTests(_Base):
    """CLI-labelled links and the workspace project cache go through the same ranking as everything else."""

    SNEAKY = "https://linear.app/acme/issue/ENG-9?return=/project/demo"

    def test_cli_payload_labels_by_path_and_the_gate_does_not_treat_it_as_a_project(self):
        lk = steer_cli.parse_link_flag(f"ENG-9={self.SNEAKY}")
        self.assertEqual(lk["kind"], "issue")
        self.assertEqual(steer_cli.parse_link_flag("Plan=https://linear.app/acme/project/onboarding-flow-7c3d")["kind"], "project")
        follow = {"kind": "notice", "subject": "Onboarding: milestone M2 slips", "body": "A day late.", "links": [lk]}
        created, rejected = self.gate(follow)
        self.assertEqual(len(created), 0)
        self.assertTrue(any("missing-project-link" in str(r) for r in rejected), rejected)
        parent = self.card(subject="Onboarding plan", links=[lk])
        self.assertEqual(self.links(self.card(parent_code=parent)), [])

    def test_an_older_row_labelled_project_on_an_issue_path_is_read_as_an_issue(self):
        legacy = {"label": "ENG-9", "url": self.SNEAKY, "kind": "project"}
        self.assertFalse(steer_validate.is_project_link(legacy))
        self.assertTrue(steer_validate.is_issue_link(legacy))
        parent = self.card(subject="Onboarding plan")
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("UPDATE items SET links_json = ? WHERE code = ?", (json.dumps([legacy]), parent))
            conn.commit()
        self.assertEqual(self.links(self.card(parent_code=parent)), [])
        created, rejected = self.gate({"kind": "notice", "subject": "Onboarding: milestone M2 slips", "body": "Late.",
                                       "parent_code": parent, "links": [legacy]})
        self.assertEqual(len(created), 0)
        self.assertTrue(any("missing-project-link" in str(r) for r in rejected), rejected)

    def test_the_thread_beats_a_conflicting_cache_and_the_cache_is_the_last_resort(self):
        p_cfg, p_cache = self.enrichment(OTHER_PROJECT)
        parent = self.card(subject="Onboarding plan", links=[PROJECT])
        follow = {"kind": "notice", "subject": "Onboarding: milestone M2 slips (ENG-214)", "body": "A day late.",
                  "parent_code": parent}
        with p_cfg, p_cache:
            created, rejected = self.gate(follow, 1)
            self.assertEqual((len(created), rejected), (1, []))
            self.assertEqual(self.links(created[0]["code"]), [PROJECT, ISSUE])        # thread, not the cached Search
            direct = self.card(subject=follow["subject"], body=follow["body"], parent_code=parent, links=[ISSUE])
            self.assertEqual(self.links(direct), [PROJECT, ISSUE])                    # same answer on the direct route
            orphan = {**follow, "parent_code": None, "topic_key": "search:new"}
            created, rejected = self.gate(orphan, 2)
            self.assertEqual((len(created), rejected), (1, []))
            self.assertEqual(self.links(created[0]["code"]), [OTHER_PROJECT, ISSUE])  # no thread: the cache fills in
            own = {**follow, "links": [{**PROJECT, "label": "Own plan", "url": PROJECT["url"] + "-own"}]}
            created, rejected = self.gate(own, 3)
            self.assertEqual((len(created), rejected), (1, []))
            self.assertEqual([lk["url"] for lk in self.links(created[0]["code"])],
                             [PROJECT["url"] + "-own", ISSUE["url"]])                 # the caller's project wins


class LegacyRefreshAndRouteShapeTests(_Base):
    """An in-place refresh reads the refreshed card's own parent; routes are read only in their structural position."""

    def legacy_topic_notice(self):
        parent = self.card(subject="Onboarding plan", links=[PROJECT])
        notice = self.card(subject="Onboarding status", topic_key="onboarding:status", parent_code=parent)
        with closing(sqlite3.connect(self.db_path)) as conn:   # stored before inheritance existed: no project link
            conn.execute("UPDATE items SET links_json = '[]' WHERE code = ?", (notice,))
            conn.commit()
        return notice

    def refresh(self):
        return {"kind": "notice", "subject": "Onboarding status: milestone M2 slips (ENG-214)", "body": "A day late.",
                "topic_key": "onboarding:status", "links": [ISSUE]}

    def test_refresh_of_a_legacy_topic_notice_takes_its_parent_before_a_conflicting_cache(self):
        notice = self.legacy_topic_notice()
        p_cfg, p_cache = self.enrichment(OTHER_PROJECT)
        with p_cfg, p_cache:
            created, rejected = self.gate(self.refresh(), 1)
        self.assertEqual((len(created), rejected), (1, []))
        self.assertEqual(created[0]["code"], notice)                 # updated in place, same card
        self.assertEqual(self.links(notice), [PROJECT, ISSUE])       # its parent's project, not the cached Search

    def test_refresh_of_a_legacy_topic_notice_without_a_cache_is_not_bounced(self):
        notice = self.legacy_topic_notice()
        created, rejected = self.gate(self.refresh(), 1)
        self.assertEqual((len(created), rejected), (1, []))
        self.assertEqual(created[0]["code"], notice)
        self.assertEqual(self.links(notice), [PROJECT, ISSUE])

    def test_a_pull_request_in_a_repo_named_project_is_a_pull_request(self):
        url = "https://github.com/acme/project/pull/42"
        lk = steer_cli.parse_link_flag(f"PR 42={url}")
        self.assertEqual(lk["kind"], "pr")
        self.assertFalse(steer_validate.is_project_link({**lk, "kind": "project"}))   # an older mislabelled copy too
        parent = self.card(subject="Onboarding plan")
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("UPDATE items SET links_json = ? WHERE code = ?", (json.dumps([{**lk, "kind": "project"}]), parent))
            conn.commit()
        self.assertEqual(self.links(self.card(parent_code=parent)), [])
        created, rejected = self.gate({"kind": "notice", "subject": "Onboarding: milestone M2 slips", "body": "Late.",
                                       "links": [ISSUE, lk]})
        self.assertEqual(len(created), 0)
        self.assertTrue(any("missing-project-link" in str(r) for r in rejected), rejected)

    def test_a_linear_workspace_named_project_keeps_issue_and_project_routes_apart(self):
        issue_url = "https://linear.app/project/issue/ENG-214"
        project_url = "https://linear.app/project/project/onboarding-flow-7c3d"
        issue = steer_cli.parse_link_flag(f"ENG-214={issue_url}")
        self.assertEqual(issue["kind"], "issue")
        self.assertEqual(steer_cli.parse_link_flag(f"Plan={project_url}")["kind"], "project")
        parent = self.card(subject="Onboarding plan")
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute("UPDATE items SET links_json = ? WHERE code = ?", (json.dumps([{**issue, "kind": "project"}]), parent))
            conn.commit()
        self.assertEqual(self.links(self.card(parent_code=parent)), [])          # the legacy copy is read as an issue
        created, rejected = self.gate({"kind": "notice", "subject": "Onboarding: milestone M2 slips", "body": "Late.",
                                       "parent_code": parent, "links": [issue]}, 1)
        self.assertEqual(len(created), 0)
        self.assertTrue(any("missing-project-link" in str(r) for r in rejected), rejected)
        real = self.card(subject="Onboarding plan", links=[{"label": "Plan", "url": project_url, "kind": "project"}])
        self.assertEqual([lk["url"] for lk in self.links(self.card(parent_code=real))], [project_url])

    def test_an_opaque_link_keeps_the_kind_its_sender_gave(self):
        board = {"label": "Board", "url": "https://tracker.example/boards/project/7", "kind": "project"}
        self.assertIsNone(steer_validate.link_path_kind(board["url"]))
        self.assertEqual(steer_cli.parse_link_flag(f"Board={board['url']}")["kind"], "link")   # never guessed as a project
        parent = self.card(subject="Onboarding plan", links=[board])
        self.assertEqual(self.links(self.card(parent_code=parent)), [board])


class GithubRouteTests(_Base):
    """GitHub routes never stand in for a tracker project, except a real GitHub Projects board."""

    GH_ISSUE = "https://github.com/acme/project/issues/42"

    def parent_with(self, links):
        parent = self.card(subject="Onboarding plan")
        with closing(sqlite3.connect(self.db_path)) as conn:   # stored as an older CLI wrote it
            conn.execute("UPDATE items SET links_json = ? WHERE code = ?", (json.dumps(links), parent))
            conn.commit()
        return parent

    def test_a_parent_holding_the_old_cli_label_for_a_github_issue_gives_no_project(self):
        legacy = {"label": "Issue 42", "url": self.GH_ISSUE, "kind": "project"}   # what the base CLI produced
        self.assertEqual(steer_cli.parse_link_flag(f"Issue 42={self.GH_ISSUE}")["kind"], "link")
        self.assertFalse(steer_validate.is_project_link(legacy))
        orphan_parent = self.parent_with([legacy])
        follow = {"kind": "notice", "subject": "Onboarding: milestone M2 slips", "body": "A day late.",
                  "parent_code": orphan_parent, "links": [ISSUE]}
        created, rejected = self.gate(follow, 1)
        self.assertEqual(len(created), 0)
        self.assertTrue(any("missing-project-link" in str(r) for r in rejected), rejected)
        self.assertEqual(self.links(self.card(parent_code=orphan_parent)), [])
        real_parent = self.parent_with([legacy, PROJECT])
        created, rejected = self.gate({**follow, "parent_code": real_parent}, 2)
        self.assertEqual((len(created), rejected), (1, []))
        self.assertEqual(self.links(created[0]["code"]), [PROJECT, ISSUE])        # the real project wins; no GitHub issue

    def test_a_github_only_card_needs_no_project_link(self):
        gh = steer_cli.parse_link_flag(f"Issue 42={self.GH_ISSUE}")
        pr = steer_cli.parse_link_flag("PR 7=https://github.com/acme/project/pull/7")
        created, rejected = self.gate({"kind": "notice", "subject": "Onboarding: milestone M2 slips",
                                       "body": "A day late.", "links": [gh, pr]})
        self.assertEqual((len(created), rejected), (1, []))

    def test_a_github_projects_board_is_a_project(self):
        board = steer_cli.parse_link_flag("Board=https://github.com/orgs/acme/projects/3")
        self.assertEqual(board["kind"], "project")
        parent = self.card(subject="Onboarding plan", links=[board])
        self.assertEqual(self.links(self.card(parent_code=parent)), [board])
        repo_page = {"label": "Repo", "url": "https://github.com/acme/project/tree/main", "kind": "project"}
        self.assertEqual(self.links(self.card(parent_code=self.parent_with([repo_page]))), [])


if __name__ == "__main__":
    unittest.main()
