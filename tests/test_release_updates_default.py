"""Release updates are on by default for a new install; a stored choice wins; one card per release."""
import datetime as dt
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


class DefaultTests(unittest.TestCase):
    def test_empty_store_turns_on_release_updates_only(self):
        for stored in (None, "{}", {"evenings-back": {"enabled": False}}):
            with self.subTest(stored=stored):
                got = steer_presets.resolve_routine_presets(stored)
                self.assertIs(got["release-updates"]["enabled"], True)
                for pid in GUARD_IDS:
                    if pid != "release-updates":
                        self.assertIs(got[pid]["enabled"], False, pid)

    def test_stored_choice_wins_and_corrupt_row_fails_closed(self):
        off = steer_presets.resolve_routine_presets({"release-updates": {"enabled": False, "updated_at": "2026-12-01T00:00:00Z"}})
        self.assertIs(off["release-updates"]["enabled"], False)
        self.assertIs(steer_presets.resolve_routine_presets({"release-updates": {"enabled": True}})["release-updates"]["enabled"], True)
        for corrupt in ("not json", "[]", {"release-updates": "on"}, {"release-updates": {"enabled": "yes"}}):
            with self.subTest(corrupt=corrupt):
                self.assertIs(steer_presets.resolve_routine_presets(corrupt)["release-updates"]["enabled"], False)

    def test_weekly_preset_defaults_are_unchanged(self):
        got = steer_presets.resolve_routine_presets(None)
        self.assertEqual({pid: got[pid]["enabled"] for pid in ("balance-deck-curate", "evenings-back", "stale-queue-sweep",
                                                              "curate-reading-mix", "patch-check")},
                         {"balance-deck-curate": True, "evenings-back": True, "stale-queue-sweep": False,
                          "curate-reading-mix": False, "patch-check": False})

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

    def ask(self, topic, context):
        args = cli.build_parser().parse_args([
            "ask", "--topic", topic, "--subject", "Steer v0.10.0 is available", "--body", "A new Steer release is ready.",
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


if __name__ == "__main__":
    unittest.main()
