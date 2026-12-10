"""Release checks use a pinned bounded fetch and the real card preflight/storage path."""
import contextlib
import io
import json
import sqlite3
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import urllib.error
import urllib.request

import desk_d
import steer_cli as cli


COMMIT_A = "a" * 40
COMMIT_B = "b" * 40
TAG_OBJ_SHA = "c" * 40


class UpdateCheckTests(unittest.TestCase):
    def release(self, tag="v0.8.0", body="Faster delivery.\nClearer setup."):
        return {"tag_name": tag, "body": body, "published_at": "2026-12-09T00:00:00Z"}

    def _mock_responses(self, payloads):
        responses = []
        for data in payloads:
            raw = data if isinstance(data, bytes) else json.dumps(data).encode()
            resp = mock.MagicMock()
            resp.__enter__.return_value.read.return_value = raw
            responses.append(resp)
        opener = mock.Mock()
        opener.open.side_effect = responses
        return opener, responses

    def fetch(self, data, *, commit=COMMIT_A, annotated=False):
        payloads = [data]
        if annotated:
            payloads.append({"object": {"type": "tag", "sha": TAG_OBJ_SHA}})
            payloads.append({"object": {"type": "commit", "sha": commit}})
        else:
            payloads.append({"object": {"type": "commit", "sha": commit}})
        opener, responses = self._mock_responses(payloads)
        with mock.patch.object(cli.urllib.request, "build_opener", return_value=opener):
            result = cli.fetch_latest_release("dmthepm/steer")
        return result, opener, responses

    def test_pinned_url_timeout_cap_canonical_link_and_annotated_tag_commit(self):
        data = self.release()
        data["html_url"] = "https://example.com/unsafe"
        result, opener, responses = self.fetch(data, commit=COMMIT_A, annotated=True)
        urls = [c.args[0].full_url for c in opener.open.call_args_list]
        self.assertEqual(urls, [
            "https://api.github.com/repos/dmthepm/steer/releases/latest",
            "https://api.github.com/repos/dmthepm/steer/git/ref/tags/v0.8.0",
            f"https://api.github.com/repos/dmthepm/steer/git/tags/{TAG_OBJ_SHA}",
        ])
        for c in opener.open.call_args_list:
            self.assertEqual(c.kwargs, {"timeout": 10})
        for resp in responses:
            resp.__enter__.return_value.read.assert_called_once_with(256 * 1024)
        self.assertEqual(result["repo"], "dmthepm/steer")
        self.assertEqual(result["target_commit"], COMMIT_A)
        self.assertEqual(result["release_url"], "https://github.com/dmthepm/steer/releases/tag/v0.8.0")

    def test_unresolvable_tag_commit_fails_closed(self):
        for bad_ref in ({"object": {"type": "commit", "sha": "short"}}, {"object": {"type": "blob", "sha": COMMIT_A}}, {}):
            opener, _ = self._mock_responses([self.release(), bad_ref])
            with self.subTest(bad_ref=bad_ref), mock.patch.object(cli.urllib.request, "build_opener", return_value=opener):
                with self.assertRaises(cli.SteerError):
                    cli.fetch_latest_release("dmthepm/steer")

    def test_trusted_repo_binding_rejects_mismatched_repo(self):
        origin_runner = mock.Mock(return_value=mock.Mock(returncode=0, stdout="https://github.com/dmthepm/steer.git\n"))
        with mock.patch.object(cli._steer_config, "get_config", return_value={"runtime": {}}):
            self.assertEqual(cli.resolve_trusted_release_repo(None, runner=origin_runner), "dmthepm/steer")
            self.assertEqual(cli.resolve_trusted_release_repo("dmthepm/steer", runner=origin_runner), "dmthepm/steer")
            with self.assertRaises(cli.SteerError):
                cli.resolve_trusted_release_repo("evil/steer", runner=origin_runner)
        with mock.patch.object(cli._steer_config, "get_config", return_value={"runtime": {"release_repo": "org/custom"}}):
            self.assertEqual(cli.resolve_trusted_release_repo(None, runner=origin_runner), "org/custom")
            with self.assertRaises(cli.SteerError):
                cli.resolve_trusted_release_repo("dmthepm/steer", runner=origin_runner)

    def test_repo_validation_precedes_network(self):
        for repo in ("https://example.com/repo", "a/b/c", "a/b?x", "a/..", "a/b\n", "a@host/repo"):
            with self.subTest(repo=repo), mock.patch.object(cli.urllib.request, "build_opener") as build:
                with self.assertRaises(cli.SteerError):
                    cli.fetch_latest_release(repo)
                build.assert_not_called()

    def test_redirects_are_refused_including_github_and_http(self):
        handler = cli._ReleaseNoRedirect()
        for url in ("https://example.com", "http://api.github.com", "https://github.com"):
            with self.subTest(url=url), self.assertRaises(cli.SteerError):
                handler.redirect_request(None, None, 302, "Found", {}, url)

    def test_oversize_and_invalid_json(self):
        for raw in (b"x" * (256 * 1024), b"not json", b"[]", b"\xff"):
            opener, _ = self._mock_responses([raw])
            with mock.patch.object(cli.urllib.request, "build_opener", return_value=opener):
                with self.assertRaises(cli.SteerError):
                    cli.fetch_latest_release("dmthepm/steer")

    def test_bad_release_fields(self):
        for data in (self.release("v0.8.0-rc1"), self.release("<script>"),
                     {**self.release(), "published_at": "<html>"}, {}):
            with self.subTest(data=data), self.assertRaises(cli.SteerError):
                self.fetch(data)

    def test_network_and_rate_limit_errors_are_safe(self):
        for error in (TimeoutError("private network details"),
                      urllib.error.URLError("private network details"),
                      urllib.error.HTTPError("", 403, "private network details", {}, None)):
            with mock.patch.object(cli.urllib.request, "build_opener") as build:
                build.return_value.open.side_effect = error
                with self.assertRaises(cli.SteerError) as raised:
                    cli.fetch_latest_release("dmthepm/steer")
                self.assertNotIn("private network details", str(raised.exception))

    def test_summary_is_plain_bounded_and_linear_on_unmatched_angles(self):
        text = '<script>do something unsafe</script>\n# Better setup\n[Notes](javascript:alert(1))\nhttps://example.com/x\n' + ('Good ' * 1000 + '\n') * 10
        summary = cli.release_summary(text)
        for token in ('<', '>', '[', ']', '`', 'https://', 'javascript', 'do something unsafe'):
            self.assertNotIn(token, summary)
        self.assertLessEqual(len(summary), 965)
        self.assertEqual(cli.release_summary(None), "Release highlights are available in the release notes.")
        # Pathological unmatched HTML and Markdown delimiters complete cleanly in linear time.
        for payload in (
            "<" * 30_000 + "\nSafe line.",
            "[" * 30_000 + "\nSafe line.",
            "[" * 30_000 + "]\nSafe line.",
            "[" * 30_000 + "](\nSafe line.",
        ):
            p_summary = cli.release_summary(payload)
            self.assertIn("Safe line.", p_summary)
            self.assertNotIn("<", p_summary)
            self.assertNotIn("[", p_summary)

    def test_installed_version_uses_exact_release_tag_then_commit_fallback(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.object(cli, "__file__", str(Path(td) / "steer_cli.py")):
            runner = mock.Mock(return_value=mock.Mock(returncode=0, stdout="v0.7.1\n"))
            self.assertEqual(cli.installed_version(runner=runner), "v0.7.1")
            self.assertIn("--exact-match", runner.call_args.args[0])
            runner.side_effect = [mock.Mock(returncode=1), mock.Mock(returncode=0, stdout="abc123\n")]
            self.assertEqual(cli.installed_version(runner=runner), "abc123")
            (Path(td) / "VERSION").write_text("v0.7.1+local\n")
            runner.reset_mock()
            self.assertEqual(cli.installed_version(runner=runner), "v0.7.1+local")
            runner.assert_not_called()
            # Copied deployments keep a 40-char commit SHA in VERSION and bind an exact semver tag in RELEASE-TAG.
            (Path(td) / "VERSION").write_text(COMMIT_A + "\n")
            self.assertEqual(cli.installed_version(runner=runner), COMMIT_A)
            (Path(td) / "RELEASE-TAG").write_text(f"v0.8.0 {COMMIT_A}\n")
            self.assertEqual(cli.installed_version(runner=runner), "v0.8.0")
            # Mismatched SHA, bare tag, prerelease, or symlink RELEASE-TAG fails closed to the VERSION hash.
            for bad in (f"v0.8.0 {COMMIT_B}\n", "v0.8.0\n", f"v0.8.0-rc.1 {COMMIT_A}\n"):
                (Path(td) / "RELEASE-TAG").write_text(bad)
                self.assertEqual(cli.installed_version(runner=runner), COMMIT_A)
            (Path(td) / "RELEASE-TAG").unlink()
            real_tag = Path(td) / "elsewhere"
            real_tag.write_text(f"v0.8.0 {COMMIT_A}\n")
            (Path(td) / "RELEASE-TAG").symlink_to(real_tag)
            self.assertEqual(cli.installed_version(runner=runner), COMMIT_A)

    def test_semver_build_metadata_and_numeric_order(self):
        self.assertEqual(cli.release_semver("v0.8.0+abc123"), (0, 8, 0))
        self.assertGreater(cli.release_semver("v0.10.0"), cli.release_semver("v0.9.9"))
        for value in ("abc123", "unknown", "v01.8.0", "v0.8.0-rc1"):
            self.assertIsNone(cli.release_semver(value))

    def run_check(self, current="v0.7.1", send=False, repo=None):
        argv = ["update-check"]
        if repo:
            argv.extend(["--repo", repo])
        if send:
            argv.append("--send")
        args = cli.build_parser().parse_args(argv)
        with mock.patch.object(cli, "installed_version", return_value=current), mock.patch.object(
            cli, "resolve_trusted_release_repo", return_value="dmthepm/steer"
        ):
            return cli.handle_update_check(args, caller_user=cli.OPERATOR_USERNAME, caller_biz=None)

    def test_check_only_and_unknown_equal_newer_installs_never_send(self):
        release, _, _ = self.fetch(self.release())
        with mock.patch.object(cli, "fetch_latest_release", return_value=release), mock.patch.object(cli, "handle_ask_or_notice") as send:
            self.assertTrue(self.run_check()["update_available"])
            for current in ("v0.8.0", "v0.8.0+local", "v0.9.0", "abc123"):
                result = self.run_check(current, send=True)
                self.assertFalse(result["update_available"])
                self.assertFalse(result["card_sent"])
            self.assertFalse(self.run_check("abc123")["comparison_known"])
            send.assert_not_called()

    def test_send_repeat_moved_tag_and_new_release_bind_exact_commit(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "desk.db"
            daemon = desk_d.DeskDaemon(path)
            daemon.close()
            release, _, _ = self.fetch(self.release(), commit=COMMIT_A)
            with mock.patch.object(cli.steer_paths, "state_dir", return_value=Path(td)), mock.patch.object(desk_d, "DEFAULT_DB", path), mock.patch.object(cli, "fetch_latest_release", return_value=release):
                self.assertTrue(self.run_check(send=True)["card_sent"])
                with sqlite3.connect(path) as conn:
                    self.assertEqual(conn.execute("SELECT value FROM meta WHERE key='release_notes_v0.8.0'").fetchone()[0], release['summary'])
                    conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES ('release_strip_dismissed','v0.8.0')")
                # Same tag + same commit is deduplicated.
                self.assertFalse(self.run_check(send=True)["card_sent"])
                # Same tag moved to a different commit revises the open approval card.
                release["target_commit"] = COMMIT_B
                self.assertTrue(self.run_check(send=True)["card_sent"])
                # Newer release tag revises the same living card.
                release.update(latest_tag="v0.9.0", target_commit=COMMIT_A, release_url="https://github.com/dmthepm/steer/releases/tag/v0.9.0")
                self.assertTrue(self.run_check(send=True)["card_sent"])
            daemon = desk_d.DeskDaemon(path)
            try:
                cards = daemon.conn.execute("SELECT * FROM items WHERE status = 'open'").fetchall()
                self.assertEqual(len(cards), 1)
                self.assertIsNone(daemon.conn.execute("SELECT value FROM meta WHERE key='release_strip_dismissed'").fetchone())
                self.assertEqual(cards[0]["subject"], "Steer v0.9.0 is available")
                self.assertEqual(cards[0]["topic_key"], "steer-release-update")
                self.assertIn("Repository: dmthepm/steer", cards[0]["context"])
                self.assertIn("Tag: v0.9.0", cards[0]["context"])
                self.assertIn(f"Commit: {COMMIT_A}", cards[0]["context"])
                self.assertEqual([opt["key"] for opt in json.loads(cards[0]["options_json"])], ["A", "B"])
            finally:
                daemon.close()

    def test_workspace_account_cannot_send_release_cards(self):
        args = cli.build_parser().parse_args(["update-check", "--send"])
        with self.assertRaises(cli.SteerError), mock.patch.object(cli, "fetch_latest_release") as fetch:
            cli.handle_update_check(args, caller_user="ops-agent", caller_biz="ops")
        fetch.assert_not_called()

    def test_json_and_human_cli_output(self):
        release, _, _ = self.fetch(self.release())
        for flags in (["--json"], []):
            out = io.StringIO()
            with mock.patch.object(cli, "installed_version", return_value="v0.7.1"), mock.patch.object(
                cli, "resolve_trusted_release_repo", return_value="dmthepm/steer"
            ), mock.patch.object(cli, "fetch_latest_release", return_value=release), contextlib.redirect_stdout(out):
                code = cli.main(["update-check", *flags], override_user=cli.OPERATOR_USERNAME)
            self.assertEqual(code, 0)
            if flags:
                parsed = json.loads(out.getvalue())
                self.assertTrue(parsed["update_available"])
                self.assertEqual(parsed["target_commit"], COMMIT_A)
            else:
                self.assertIn("update available", out.getvalue())

    def test_send_and_dry_run_are_mutually_exclusive(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.build_parser().parse_args(["update-check", "--send", "--dry-run"])
