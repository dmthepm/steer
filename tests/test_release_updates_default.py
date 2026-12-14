"""Release updates are on by default for a new install; a stored choice wins; one card per release."""
import datetime as dt
import json
import re
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import deck_pwa
import demo_mode
import desk_d
import preset_runner
import steer_cli as cli
import steer_guards
import steer_presets

COMMIT = "a" * 40
CONFIG = {"local_owner": "ops", "workspaces": [{"id": "ops", "orchestrator": "ops-orchestrator"}]}
# 10:00 UTC, after the daily 09:00 UTC release slot.
DAY = dt.datetime(2026, 12, 11, 10, 0, tzinfo=dt.timezone.utc).timestamp()
GUARD_IDS = [s["id"] for s in steer_guards.GUARD_SPECS]


COMMIT_B = "b" * 40


def release(tag="v0.10.0", commit=COMMIT, summary="Faster delivery."):
    return {"repo": "dmthepm/steer", "latest_tag": tag, "target_commit": commit,
            "release_url": f"https://github.com/dmthepm/steer/releases/tag/{tag}",
            "summary": summary, "published_at": "2026-12-10T00:00:00Z"}


def card_target(context):
    """The test's own reading of a card's approval lines, independent of the code under test."""
    found = dict(re.findall(r"(?m)^- (Repository|Tag|Commit): (\S+)$", context))
    return (found.get("Repository", "").lower() or None, found.get("Tag"), found.get("Commit"))


def target_context(tag, commit, repo="dmthepm/steer"):
    return f"## Approval target\n- Repository: {repo}\n- Tag: {tag}\n- Commit: {commit}"


class DefaultTests(unittest.TestCase):
    def test_untouched_snapshot_inherits_new_default_only_for_release_guard(self):
        snapshot = json.dumps({
            "stale-queue-sweep": {"enabled": True, "slot": "fri_1700", "updated_at": "2026-12-01T00:00:00Z"},
            "release-updates": {"enabled": False, "slot": "mon_0800", "updated_at": None},
            "evenings-back": {"enabled": False, "slot": "sun_1730", "updated_at": None},
        })
        got = steer_presets.resolve_routine_presets(snapshot)
        self.assertEqual(got["release-updates"], {"enabled": True, "slot": "mon_0800", "updated_at": None})
        self.assertTrue(got["stale-queue-sweep"]["enabled"])
        self.assertFalse(got["evenings-back"]["enabled"])

    def test_invalid_or_missing_timestamp_cannot_become_an_untouched_snapshot_on_save(self):
        for entry in ({"enabled": False}, {"enabled": "yes", "updated_at": None},
                      {"enabled": False, "slot": [], "updated_at": None},
                      *({"enabled": True, "updated_at": ts} for ts in
                        (1, False, {}, [], "", "bogus", "2026-02-30T00:00:00Z"))):
            with self.subTest(entry=entry), tempfile.TemporaryDirectory() as td, \
                    closing(desk_d.DeskDaemon(Path(td) / "desk.db")) as daemon:
                daemon.conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES ('routine_presets',?)",
                                    (json.dumps({"release-updates": entry}),))
                daemon.conn.commit()
                self.assertFalse(daemon.get_routine_presets()["release-updates"]["enabled"])
                daemon.set_routine_preset("stale-queue-sweep", {"enabled": True})
                self.assertFalse(daemon.get_routine_presets()["release-updates"]["enabled"])

    def test_upgrade_then_unrelated_edits_preserve_default_and_later_opt_out(self):
        with tempfile.TemporaryDirectory() as td, closing(desk_d.DeskDaemon(Path(td) / "desk.db")) as daemon:
            daemon.conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES ('routine_presets',?)",
                                (json.dumps({"release-updates": {"enabled": False, "slot": "mon_0800",
                                                                 "updated_at": None}}),))
            daemon.conn.commit()
            daemon.set_routine_preset("stale-queue-sweep", {"enabled": True})
            self.assertTrue(daemon.get_routine_presets()["release-updates"]["enabled"])
            off = daemon.set_routine_preset("release-updates", {"enabled": False})
            self.assertFalse(off["enabled"])
            self.assertIsNotNone(desk_d.parse_iso(off["updated_at"]))
            daemon.set_routine_preset("stale-queue-sweep", {"enabled": False})
            self.assertEqual(daemon.get_routine_presets()["release-updates"], off)

    def test_empty_store_turns_on_release_updates_only(self):
        for stored in (None, "{}", {"evenings-back": {"enabled": False}}):
            with self.subTest(stored=stored):
                got = steer_presets.resolve_routine_presets(stored)
                self.assertIs(got["release-updates"]["enabled"], True)
                for pid in GUARD_IDS:
                    if pid != "release-updates":
                        self.assertIs(got[pid]["enabled"], False, pid)

    def test_stored_choice_wins_and_corrupt_row_fails_closed(self):
        off = steer_presets.resolve_routine_presets({"release-updates": {
            "enabled": False, "slot": "mon_0800", "updated_at": "2026-12-01T00:00:00Z"}})
        self.assertIs(off["release-updates"]["enabled"], False)
        self.assertIs(steer_presets.resolve_routine_presets({"release-updates": {"enabled": True}})["release-updates"]["enabled"], True)
        for corrupt in ("not json", "[]", {"release-updates": "on"}, {"release-updates": {"enabled": "yes"}}):
            with self.subTest(corrupt=corrupt):
                self.assertIs(steer_presets.resolve_routine_presets(corrupt)["release-updates"]["enabled"], False)

    def test_weekly_preset_defaults_are_unchanged(self):
        got = steer_presets.resolve_routine_presets(None)
        self.assertEqual({pid: got[pid]["enabled"] for pid in ("balance-deck-curate", "evenings-back", "stale-queue-sweep",
                                                              "curate-reading-mix", "patch-check", "product-council")},
                         {"balance-deck-curate": True, "evenings-back": True, "stale-queue-sweep": False,
                          "curate-reading-mix": False, "patch-check": False, "product-council": False})

    def test_demo_never_starts_the_guard_timer(self):
        with mock.patch.object(demo_mode, "run_demo_cli", return_value=0) as demo, \
                mock.patch.object(steer_guards, "tick") as tick, mock.patch.object(cli, "handle_update_check") as check:
            self.assertEqual(deck_pwa.main(["--demo"]), 0)
        demo.assert_called_once()
        tick.assert_not_called()
        check.assert_not_called()


class FirstRunTests(unittest.TestCase):
    """A fresh install with no stored preset choice, ticked by the server timer."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "desk.db"
        desk_d.DeskDaemon(self.path).close()
        for target, value in ((cli.steer_paths, "state_dir"), (cli, "resolve_trusted_release_repo")):
            patcher = mock.patch.object(target, value, return_value=self.root if value == "state_dir" else "dmthepm/steer")
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(cli, "installed_herdr_version", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(desk_d, "DEFAULT_DB", self.path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tick(self, now, *, current="v0.9.2", fetch=None):
        fetch = fetch or mock.Mock(return_value=release())
        with mock.patch.object(cli, "installed_version", return_value=current), \
                mock.patch.object(cli, "fetch_latest_release", fetch):
            return preset_runner.tick(self.path, CONFIG, now=now, only="release-updates")

    def cards(self):
        with closing(sqlite3.connect(self.path)) as conn, conn:
            return conn.execute("SELECT code, status, subject FROM items WHERE topic_key = 'steer-release-update'").fetchall()

    def open_targets(self):
        """(code, parsed target) of every open release card, current and legacy topics."""
        with closing(sqlite3.connect(self.path)) as conn, conn:
            rows = conn.execute("SELECT code, context FROM items WHERE status = 'open' AND "
                                "(topic_key = 'steer-release-update' OR topic_key LIKE 'steer-update-%')").fetchall()
        return [(code, card_target(ctx)) for code, ctx in rows]

    def ask(self, topic, context, subject="Steer v0.10.0 is available"):
        args = cli.build_parser().parse_args([
            "ask", "--topic", topic, "--subject", subject, "--body", "A new Steer release is ready.",
            "--context", context, "--opt", "A:Update Steer now|rec", "--opt", "B:Not now", "--db", str(self.path), "--send"])
        cli.handle_ask_or_notice(args, kind="question", caller_user=cli.OPERATOR_USERNAME, caller_biz=None)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            return conn.execute("SELECT code FROM items ORDER BY id DESC LIMIT 1").fetchone()[0]

    def answer_open(self):
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("UPDATE items SET status = 'answered', resolved_at = '2026-12-11T00:00:00Z' WHERE status = 'open'")

    def test_moved_tag_back_to_a_reopens_a_and_folds_b(self):
        a, b = mock.Mock(return_value=release()), mock.Mock(return_value=release(commit=COMMIT_B))
        self.tick(DAY, fetch=a)
        self.tick(DAY + 86400, fetch=b)
        self.assertEqual([t for _c, t in self.open_targets()], [("dmthepm/steer", "v0.10.0", COMMIT_B)])
        self.tick(DAY + 2 * 86400, fetch=a)
        self.assertEqual([t for _c, t in self.open_targets()], [("dmthepm/steer", "v0.10.0", COMMIT)])
        self.tick(DAY + 3 * 86400, fetch=a)
        self.assertEqual(len(self.cards()), 3)  # A, B, A again; the fourth check found the open A card

    def test_declined_a_then_b_then_a_folds_b_and_stays_quiet(self):
        a, b = mock.Mock(return_value=release()), mock.Mock(return_value=release(commit=COMMIT_B))
        self.tick(DAY, fetch=a)
        self.answer_open()
        self.tick(DAY + 86400, fetch=b)
        self.assertEqual(len(self.open_targets()), 1)
        self.tick(DAY + 2 * 86400, fetch=a)
        self.assertEqual(self.open_targets(), [])  # B folded into the declined A card; A is not offered again
        self.assertEqual(len(self.cards()), 2)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            declined_a = conn.execute("SELECT code FROM items ORDER BY id LIMIT 1").fetchone()[0]
            self.assertEqual(conn.execute("SELECT folded_into FROM items ORDER BY id DESC LIMIT 1").fetchone()[0], declined_a)

    def test_legacy_rows_match_repo_tag_and_commit_not_tag_alone(self):
        tag_only = self.ask("steer-update-v0.10.0", "## Approval target\n- Tag: v0.10.0")
        other_repo = self.ask("steer-release-update", f"## Approval target\n- Repository: someone/steer\n- Tag: v0.10.0\n- Commit: {COMMIT}")
        self.tick(DAY)
        open_now = self.open_targets()
        self.assertEqual([t for _c, t in open_now], [("dmthepm/steer", "v0.10.0", COMMIT)])
        self.assertNotIn(open_now[0][0], (tag_only, other_repo))
        with closing(sqlite3.connect(self.path)) as conn, conn:
            folded = dict(conn.execute("SELECT code, folded_into FROM items WHERE code IN (?, ?)", (tag_only, other_repo)).fetchall())
        self.assertEqual(folded, {tag_only: open_now[0][0], other_repo: open_now[0][0]})

    def test_legacy_row_for_the_exact_target_counts_as_sent(self):
        legacy = self.ask("steer-update-v0.10.0", f"## Approval target\n- Repository: dmthepm/steer\n- Tag: v0.10.0\n- Commit: {COMMIT}")
        result = self.tick(DAY)
        self.assertEqual(result["runs"][0]["last_result"], "checked")
        self.assertEqual(self.cards(), [])
        self.assertEqual(self.open_targets(), [(legacy, ("dmthepm/steer", "v0.10.0", COMMIT))])

    def status(self, code):
        with closing(sqlite3.connect(self.path)) as conn, conn:
            return conn.execute("SELECT status, folded_into, decision_id FROM items WHERE code = ?", (code,)).fetchone()

    def legacy(self, tag, commit=COMMIT):
        return self.ask(f"steer-update-{tag}", target_context(tag, commit), subject=f"Steer {tag} is available")

    def test_unrelated_cards_on_lookalike_topics_are_never_touched(self):
        training = self.ask("steer-update-training", "## Approval target\n- Tag: v0.10.0", subject="Approve the training schedule?")
        no_shape = self.ask("steer-update-v0.9.0", "## Notes\n- Tag: v0.9.0", subject="Old note")
        wrong_tag = self.ask("steer-update-v0.8.0", target_context("v0.10.0", COMMIT_B), subject="Mismatched")
        self.tick(DAY, fetch=mock.Mock(return_value=release(commit=COMMIT_B)))  # sends a card, reconciles
        self.tick(DAY + 86400, current="v0.10.0")  # verified no update: withdraws release approvals
        for code in (training, no_shape, wrong_tag):
            self.assertEqual(self.status(code), ("open", None, None), code)
        self.assertEqual(self.status(self.cards()[0][0])[0], "delivered")  # the real release card was withdrawn

    def test_full_legacy_set_and_duplicate_exact_matches_reconcile_to_one(self):
        old = [self.legacy(f"v0.{n}.0") for n in range(1, 23)]  # 22 distinct open legacy releases
        exact_legacy = self.legacy("v0.10.0")
        exact_canonical = self.ask("steer-release-update", target_context("v0.10.0", COMMIT))
        result = self.tick(DAY)
        self.assertEqual(result["runs"][0]["last_result"], "checked")
        self.assertEqual([c for c, _t in self.open_targets()], [exact_canonical])
        for code in old + [exact_legacy]:
            self.assertEqual(self.status(code)[:2], ("delivered", exact_canonical), code)
        self.assertEqual(self.cards(), [(exact_canonical, "open", "Steer v0.10.0 is available")])  # nothing new sent

    def test_a_fold_that_cannot_happen_is_reported_not_ignored(self):
        stuck = self.legacy("v0.9.0")
        with closing(sqlite3.connect(self.path)) as conn, conn:
            item_id = conn.execute("SELECT id FROM items WHERE code = ?", (stuck,)).fetchone()[0]
            conn.execute("INSERT INTO attachment_deliveries(item_id, owner, target_agent, file_name, file_path, file_sha256, "
                         "file_size, status, created_at, updated_at) VALUES (?, 'ops', 'ops-orchestrator', 'a.png', 'a.png', "
                         "?, 1, 'queued', '2026-12-11T00:00:00Z', '2026-12-11T00:00:00Z')", (item_id, "0" * 64))
        result = self.tick(DAY)
        self.assertEqual(result["runs"][0]["last_result"], "error")
        self.assertEqual(sorted(c for c, _t in self.open_targets()), sorted([stuck, self.cards()[0][0]]))
        args = cli.build_parser().parse_args(["update-check", "--send"])
        with mock.patch.object(cli, "installed_version", return_value="v0.9.2"), \
                mock.patch.object(cli, "fetch_latest_release", return_value=release()):
            res = cli.handle_update_check(args, caller_user=cli.OPERATOR_USERNAME, caller_biz=None, db_path=self.path)
        self.assertEqual((res["ok"], res["unreconciled_cards"]), (False, [stuck]))

    def test_verified_no_update_withdraws_without_sending_and_can_offer_again(self):
        self.tick(DAY)
        sent = self.cards()[0][0]
        # Unknown version, a failed check, and a read-only check leave the approval open.
        self.tick(DAY + 86400, current="c163b6f")
        self.tick(DAY + 2 * 86400, fetch=mock.Mock(side_effect=cli.SteerError("GitHub release check failed")))
        args = cli.build_parser().parse_args(["update-check"])
        with mock.patch.object(cli, "installed_version", return_value="v0.9.2"), \
                mock.patch.object(cli, "fetch_latest_release", return_value=release("v0.9.2")):
            cli.handle_update_check(args, caller_user=cli.OPERATOR_USERNAME, caller_biz=None, db_path=self.path)
        self.assertEqual(self.status(sent)[0], "open")
        # The verified latest release reverts to the installed one: withdrawn, nothing sent.
        result = self.tick(DAY + 3 * 86400, fetch=mock.Mock(return_value=release("v0.9.2")))
        self.assertEqual(result["runs"][0]["last_result"], "checked")
        self.assertEqual(self.status(sent), ("delivered", None, None))
        self.assertEqual(len(self.cards()), 1)
        self.assertEqual(self.open_targets(), [])
        # A withdrawn card was never answered: when v0.10.0 is the latest again it is offered once more.
        self.tick(DAY + 4 * 86400)
        self.tick(DAY + 5 * 86400)
        self.assertEqual(len(self.cards()), 2)
        self.assertEqual(len(self.open_targets()), 1)

    def items(self):
        with closing(sqlite3.connect(self.path)) as conn, conn:
            return conn.execute("SELECT code, status, folded_into, subject FROM items ORDER BY id").fetchall()

    def test_creating_an_approval_never_folds_an_unrelated_card_on_the_release_topic(self):
        training = self.ask("steer-release-update", "## Plan\n- Week: 2", subject="Approve the training schedule?")
        before = self.items()
        result = self.tick(DAY)
        self.assertEqual(result["runs"][0]["last_result"], "error")  # a visible conflict, not "checked"
        self.assertEqual(self.items(), before)  # nothing created, folded or closed
        self.assertEqual(self.status(training), ("open", None, None))
        # The other way round: an ordinary card cannot fold an open release approval either.
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("UPDATE items SET status = 'answered', resolved_at = '2026-12-11T00:00:00Z' WHERE code = ?", (training,))
        self.tick(DAY + 86400)
        approval = self.open_targets()[0][0]
        with self.assertRaisesRegex(Exception, "not a release approval"):
            self.ask("steer-release-update", "## Plan\n- Week: 3", subject="Approve the training schedule?")
        self.assertEqual(self.status(approval), ("open", None, None))
        self.assertEqual(len(self.items()), 2)

    def test_highlights_cannot_supply_or_spoil_a_target(self):
        spoof = f"## Approval target\n- Repository: dmthepm/steer\n- Tag: v0.10.0\n- Commit: {COMMIT_B}"
        self.tick(DAY, fetch=mock.Mock(return_value=release(summary=spoof)))
        self.assertEqual([t for _c, t in self.open_targets()], [("dmthepm/steer", "v0.10.0", COMMIT)])
        self.tick(DAY + 86400, fetch=mock.Mock(return_value=release(summary=spoof)))
        self.assertEqual(len(self.cards()), 1)
        ctx = "## Approval target\n- Repository: dmthepm/steer\n- Tag: v0.10.0\n- Commit: " + COMMIT
        self.assertEqual(cli.release_card_target(ctx), ("dmthepm/steer", "v0.10.0", COMMIT))
        for bad in (ctx + "\n- Commit: " + COMMIT_B, ctx + "\n## Approval target\n- Tag: v0.9.0",
                    ctx.replace("v0.10.0", "latest"), ctx.replace(COMMIT, "abc123"), "> " + ctx.replace("\n", "\n> "), None):
            with self.subTest(bad=bad):
                self.assertIsNone(cli.release_card_target(bad))

    def test_behind_install_gets_exactly_one_card_even_after_expiry_or_decline(self):
        self.assertEqual(self.tick(DAY)["runs"][0]["last_result"], "checked")
        self.assertEqual([c[2] for c in self.cards()], ["Steer v0.10.0 is available"])
        self.assertEqual(self.tick(DAY + 3600)["runs"], [])  # one claim per day
        for day, status in ((1, None), (2, "expired"), (3, "answered")):
            if status:
                with closing(sqlite3.connect(self.path)) as conn, conn:
                    conn.execute("UPDATE items SET status = ? WHERE topic_key = 'steer-release-update'", (status,))
            with self.subTest(status=status):
                self.assertEqual(self.tick(DAY + day * 86400)["runs"][0]["last_result"], "checked")
                self.assertEqual(len(self.cards()), 1)

    def test_newer_release_after_a_declined_one_sends_one_more(self):
        self.tick(DAY)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("UPDATE items SET status = 'answered' WHERE topic_key = 'steer-release-update'")
        self.tick(DAY + 86400, fetch=mock.Mock(return_value=release("v0.11.0")))
        self.tick(DAY + 2 * 86400, fetch=mock.Mock(return_value=release("v0.11.0")))
        self.assertEqual(sorted(c[2] for c in self.cards()), ["Steer v0.10.0 is available", "Steer v0.11.0 is available"])

    def test_current_install_gets_no_card(self):
        for day, current in enumerate(("v0.10.0", "v0.11.0", "c163b6f")):
            with self.subTest(current=current):
                self.assertEqual(self.tick(DAY + day * 86400, current=current)["runs"][0]["last_result"], "checked")
        self.assertEqual(self.cards(), [])

    def test_offline_or_github_error_is_quiet_and_retries_only_next_day(self):
        down = mock.Mock(side_effect=cli.SteerError("GitHub release check failed; check network access and retry"))
        result = self.tick(DAY, fetch=down)
        self.assertEqual(result["runs"][0]["last_result"], "error")
        for minute in range(1, 30):
            self.assertEqual(self.tick(DAY + minute * 60, fetch=down)["runs"], [])
        self.assertEqual(down.call_count, 1)
        self.assertEqual(self.cards(), [])
        with closing(sqlite3.connect(self.path)) as conn, conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM items").fetchone()[0], 0)

    def test_desktop_outage_does_not_fail_daily_guard_or_suppress_steer(self):
        with mock.patch.object(cli, "installed_herdr_version", return_value="0.1.20"), \
                mock.patch.object(cli, "fetch_herdr_release", side_effect=TimeoutError) as fetch:
            self.assertEqual(self.tick(DAY)["runs"][0]["last_result"], "checked")
            self.assertEqual(self.tick(DAY + 60)["runs"], [])
            fetch.assert_called_once()
        self.assertEqual(len(self.cards()), 1)

    def test_stored_off_stays_off(self):
        daemon = desk_d.DeskDaemon(self.path)
        try:
            daemon.set_routine_preset("release-updates", {"enabled": False})
        finally:
            daemon.close()
        fetch = mock.Mock(return_value=release())
        self.assertEqual(self.tick(DAY, fetch=fetch)["runs"], [])
        fetch.assert_not_called()
        self.assertEqual(self.cards(), [])


class OddPathTests(unittest.TestCase):
    @mock.patch.object(cli, "installed_herdr_version", new=lambda **kwargs: None)
    def test_reads_and_folds_use_the_same_db_when_the_path_has_hash_and_question_mark(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        decoy = Path(tmp.name) / "a"
        decoy.mkdir()
        desk_d.DeskDaemon(decoy / "desk.db").close()  # what a raw "file:<path>" URI would open instead
        root = Path(tmp.name) / "a#b?c"
        root.mkdir()
        path = root / "desk.db"
        desk_d.DeskDaemon(path).close()
        args = cli.build_parser().parse_args(["ask", "--topic", "steer-update-v0.9.0", "--subject", "Steer v0.9.0 is available",
                                              "--body", "A new Steer release is ready.", "--context", target_context("v0.9.0", COMMIT),
                                              "--opt", "A:Update|rec", "--opt", "B:Not now", "--db", str(path), "--send"])
        cli.handle_ask_or_notice(args, kind="question", caller_user=cli.OPERATOR_USERNAME, caller_biz=None)
        with mock.patch.object(cli, "resolve_trusted_release_repo", return_value="dmthepm/steer"), \
                mock.patch.object(cli, "installed_version", return_value="v0.9.2"), \
                mock.patch.object(cli, "fetch_latest_release", return_value=release("v0.9.2")):
            res = cli.handle_update_check(cli.build_parser().parse_args(["update-check", "--send"]),
                                          caller_user=cli.OPERATOR_USERNAME, caller_biz=None, db_path=path)
        self.assertTrue(res["ok"])
        with closing(sqlite3.connect(path)) as conn, conn:
            self.assertEqual(conn.execute("SELECT status FROM items").fetchall(), [("delivered",)])


if __name__ == "__main__":
    unittest.main()
