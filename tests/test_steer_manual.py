#!/usr/bin/env python3
"""`steer --skill`, `steer schema`, `steer changelog` and the once-per-change notice."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import agent_currency
import steer_cli
import steer_manual as manual
import steer_setup


def _cli(*argv: str):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            rc = steer_cli.main(list(argv), override_user="someone-else")
        except SystemExit as exc:
            rc = exc.code
    return rc, out.getvalue(), err.getvalue()


def _subparsers(parser):
    import argparse

    return next((a.choices for a in parser._actions if isinstance(a, argparse._SubParsersAction)), {})


class ManualTests(unittest.TestCase):
    def test_skill_flag_prints_the_manual_and_exits_zero_for_any_caller(self) -> None:
        rc, out, err = _cli("--skill")
        self.assertEqual((rc, err), (0, ""))
        self.assertTrue(out.startswith("# Steer manual\n"))
        self.assertIn("## 5. Command reference (generated from this CLI)", out)
        self.assertEqual(out, manual.manual_text(steer_cli.build_parser()))

    def test_generated_reference_covers_every_verb_subverb_and_visible_flag(self) -> None:
        import argparse

        parser = steer_cli.build_parser()
        text = manual.manual_text(parser)
        for verb, sub in _subparsers(parser).items():
            self.assertIn(f"### `steer {verb}`", text)
            for name in _subparsers(sub):
                self.assertIn(f"### `steer {verb} {name}`", text)
            section = text.split(f"### `steer {verb}`", 1)[1]
            for action in sub._actions:
                if action.option_strings and action.help != argparse.SUPPRESS and action.dest != "help":
                    self.assertIn(action.option_strings[0], section, f"steer {verb} {action.option_strings[0]}")
        self.assertNotIn("==SUPPRESS==", text)

    def test_manual_states_no_version_and_no_home_path(self) -> None:
        text = manual.manual_text(steer_cli.build_parser())
        self.assertEqual(agent_currency._VERSION_TOKEN_RE.findall(text), [])
        self.assertIsNone(agent_currency._HOME_PATH_RE.search(text))


class SchemaTests(unittest.TestCase):
    def test_schema_matches_the_live_parser(self) -> None:
        rc, out, _ = _cli("schema", "--json")
        doc = json.loads(out)
        parser = steer_cli.build_parser()
        self.assertEqual((rc, doc["schema"], doc["command"]), (0, manual.SCHEMA_ID, "steer"))
        self.assertEqual(sorted(doc["commands"]), sorted(_subparsers(parser)))
        ask = doc["commands"]["ask"]
        by_flag = {o["flags"][0]: o for o in ask["options"]}
        self.assertTrue(by_flag["--subject"]["required"])
        self.assertTrue(by_flag["--opt"]["repeatable"])
        self.assertFalse(by_flag["--send"]["takes_value"])
        self.assertEqual(by_flag["--urgency"]["choices"], ["normal", "urgent", "routine"])
        self.assertEqual(by_flag["--urgency"]["default"], "normal")
        self.assertEqual([p["name"] for p in doc["commands"]["reply"]["positionals"]], ["code", "text"])
        self.assertNotIn("--remote", [o["flags"][0] for o in doc["commands"]["reply"]["options"]])  # hidden flag
        self.assertEqual(doc["commands"]["update-check"]["exclusive"], [["--send", "--dry-run"]])
        self.assertIn("agents", {o["flags"][0]: o for o in doc["commands"]["doctor"]["options"]}["--phase"]["choices"])

    def test_schema_narrows_to_one_command_and_rejects_unknown_paths(self) -> None:
        rc, out, _ = _cli("schema", "focus", "set", "--json")
        doc = json.loads(out)
        self.assertEqual((rc, doc["command"]), (0, "steer focus set"))
        self.assertIn("--headline", [o["flags"][0] for o in doc["options"]])
        rc, out, _ = _cli("schema", "visual")
        self.assertEqual(rc, 0)
        self.assertIn("steer visual render", out)
        rc, out, err = _cli("schema", "nope")
        self.assertEqual(rc, 1)
        self.assertIn("unknown command: steer nope", err)


class ChangelogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / manual.NOTES_FILENAME).write_text(json.dumps({"schema": manual.NOTES_SCHEMA, "releases": [
            {"version": "v0.2.0", "date": "2026-12-06", "title": "Second", "highlights": ["Two"]},
            {"version": "unreleased", "title": "Next", "highlights": ["Soon", 7, "  "]},
            {"version": "v0.10.0", "date": "2026-12-10", "title": "Tenth", "highlights": []},
            {"version": "v0.9.0", "date": "bad-date", "title": "Ninth"},
            {"version": "not-a-version", "title": "dropped"},
            "junk",
        ]}))

    def log(self, since, current="abc1234", **kw):
        return manual.changelog(since, root=self.root, current=current, **kw)

    def test_entries_are_validated_and_ordered_newest_first(self) -> None:
        entries = manual.load_release_notes(self.root)
        self.assertEqual([e["version"] for e in entries], ["unreleased", "v0.10.0", "v0.9.0", "v0.2.0"])
        self.assertEqual(entries[0]["highlights"], ["Soon"])
        self.assertEqual(entries[2]["date"], "")
        (self.root / manual.NOTES_FILENAME).write_text("{broken")
        self.assertEqual(manual.load_release_notes(self.root), [])

    def test_since_a_release_lists_only_newer_entries(self) -> None:
        res = self.log("v0.9.0")
        self.assertEqual([e["version"] for e in res["releases"]], ["unreleased", "v0.10.0"])
        self.assertTrue(res["since_known"])
        # An install exactly on a release tag has nothing unreleased.
        self.assertEqual([e["version"] for e in self.log("v0.2.0", current="v0.10.0")["releases"]], ["v0.10.0", "v0.9.0"])
        self.assertEqual(self.log("v0.10.0", current="v0.10.0")["releases"], [])

    def test_unknown_since_falls_back_to_the_latest_and_says_so(self) -> None:
        res = self.log("deadbeef", limit=2)
        self.assertFalse(res["since_known"])
        self.assertEqual([e["version"] for e in res["releases"]], ["unreleased", "v0.10.0"])
        self.assertIsNone(self.log(None)["since_known"])
        for bad in ("-x", "a b", "../etc", "x" * 65):
            with self.subTest(bad=bad), self.assertRaises(steer_cli.SteerError):
                self.log(bad)
        with self.assertRaises(steer_cli.SteerError):
            self.log(None, limit=0)

    def test_git_checkout_adds_commit_subjects_and_places_a_commit(self) -> None:
        (self.root / ".git").mkdir()
        calls = []

        def runner(argv, **_kw):
            calls.append(argv[3:])
            if argv[3] == "describe":
                return SimpleNamespace(returncode=0, stdout="v0.9.0\n")
            return SimpleNamespace(returncode=0, stdout="Add a thing\n\nFix\x07 another\n")

        res = self.log("abc1234", runner=runner)
        self.assertTrue(res["since_known"])
        self.assertEqual([e["version"] for e in res["releases"]], ["unreleased", "v0.10.0"])
        self.assertEqual(res["commits"], ["Add a thing", "Fix  another"])
        self.assertEqual(calls[1][-1], "abc1234..HEAD")

    def test_cli_prints_human_and_json(self) -> None:
        rc, out, _ = _cli("changelog", "--since", "v0.9.1", "--json")
        doc = json.loads(out)
        self.assertEqual((rc, doc["ok"], doc["since"]), (0, True, "v0.9.1"))
        self.assertIn("v0.9.2", [e["version"] for e in doc["releases"]])
        rc, out, _ = _cli("changelog", "--since", "v0.9.1")
        self.assertEqual(rc, 0)
        self.assertIn("Steer changes since v0.9.1", out)
        rc, _, err = _cli("changelog", "--since", "bad value")
        self.assertEqual(rc, 1)
        self.assertIn("--since must be a release tag or commit", err)

    def test_shipped_notes_cover_every_release_tag(self) -> None:
        entries = manual.load_release_notes(ROOT)
        versions = [e["version"] for e in entries]
        self.assertEqual(len(versions), len(set(versions)))
        self.assertTrue(entries, "release-notes.json must parse")
        self.assertIn(manual.NOTES_FILENAME, steer_setup.SHARED_RELEASE_CLI_FILES)
        proc = subprocess.run(["git", "-C", str(ROOT), "tag", "--list", "v[0-9]*"], capture_output=True, text=True)
        tags = [t for t in proc.stdout.split() if steer_cli.release_semver(t)] if proc.returncode == 0 else []
        if not tags:
            self.skipTest("no release tags in this checkout")
        self.assertEqual(sorted(set(tags) - set(versions)), [], "add each release's notes to release-notes.json")


class NoticeTests(unittest.TestCase):
    def setUp(self) -> None:
        # A stamp is kept only in a folder nobody else may write; a 0002 umask would make every fixture one.
        self.addCleanup(os.umask, os.umask(0o022))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "install"
        self.state = Path(self.tmp.name) / "state"
        self.root.mkdir()
        self.version = "a" * 40
        self.set_version(self.version)

    def set_version(self, value: str) -> None:
        (self.root / "VERSION").write_text(value + "\n")
        self.version = value

    def pending(self, **kw):
        return manual.pending_notice(self.state, root=self.root, version_fn=lambda: self.version[:7], **kw)

    def test_first_run_stamps_silently_then_a_change_is_said_once(self) -> None:
        self.assertIsNone(self.pending())
        self.assertEqual(manual.read_seen(self.state)["version"], "aaaaaaa")
        self.assertEqual(os.stat(self.state / manual.SEEN_FILENAME).st_mode & 0o777, 0o600)
        self.assertIsNone(self.pending())
        self.set_version("b" * 40)
        notice = self.pending()
        self.assertEqual(notice["kind"], "version")
        self.assertEqual(notice["line"], "Steer changed aaaaaaa -> bbbbbbb. Run `steer changelog --since aaaaaaa` to see what is new.")
        self.assertEqual(self.pending()["line"], notice["line"])  # not shown yet, so still pending
        manual.write_seen(self.state, notice["stamp"])
        self.assertIsNone(self.pending())

    def test_note_is_said_once_after_any_version_line(self) -> None:
        note = Path(self.tmp.name) / agent_currency.NOTE_FILENAME
        note.write_text(json.dumps({"schema": agent_currency.NOTE_SCHEMA, "digest": "d1", "summary": "agent currency: 3 drift items"}))
        self.assertIsNone(self.pending())  # first run: stamp only
        notice = self.pending(note_path=note)
        self.assertEqual(notice["kind"], "note")
        self.assertIn("agent currency: 3 drift items. Run `steer doctor --phase agents`", notice["line"])
        manual.write_seen(self.state, notice["stamp"])
        self.assertIsNone(self.pending(note_path=note))
        self.set_version("c" * 40)
        note.write_text(json.dumps({"schema": agent_currency.NOTE_SCHEMA, "digest": "d2", "summary": "agent currency: 1 drift items"}))
        first = self.pending(note_path=note)
        self.assertEqual(first["kind"], "version")
        manual.write_seen(self.state, first["stamp"])
        self.assertEqual(self.pending(note_path=note)["kind"], "note")
        note.write_text(json.dumps({"schema": agent_currency.NOTE_SCHEMA, "digest": "", "summary": ""}))
        self.assertIsNone(self.pending(note_path=note))

    def test_unwritable_state_dir_and_unknown_version_stay_silent(self) -> None:
        blocker = Path(self.tmp.name) / "file"
        blocker.write_text("x")
        self.assertFalse(manual.write_seen(blocker / "state", {"version": "x"}))
        (self.root / "VERSION").unlink()
        self.assertEqual(manual.version_key(self.root), "")
        self.assertIsNone(self.pending())

    def test_a_stamp_that_is_not_a_plain_small_file_is_refused_without_waiting(self) -> None:
        self.state.mkdir()
        stamp = self.state / manual.SEEN_FILENAME
        os.mkfifo(stamp)
        # In a child with a time limit: a reader that opens the FIFO and waits for a writer never comes back.
        code = ("import pathlib, sys; sys.path.insert(0, sys.argv[1]); import steer_manual; "
                "print(steer_manual.read_seen(pathlib.Path(sys.argv[2])))")
        proc = subprocess.run([sys.executable, "-B", "-c", code, str(ROOT), str(self.state)],
                              capture_output=True, text=True, timeout=30)
        self.assertEqual((proc.returncode, proc.stdout.strip()), (0, "{}"), proc.stderr)
        stamp.unlink()
        elsewhere = Path(self.tmp.name) / "elsewhere.json"
        elsewhere.write_text(json.dumps({"version": "x", "key": "k"}))
        stamp.symlink_to(elsewhere)
        self.assertEqual(manual.read_seen(self.state), {})
        stamp.unlink()
        stamp.write_text(json.dumps({"version": "x", "pad": "p" * 5000}))
        self.assertEqual(manual.read_seen(self.state), {})
        stamp.write_text(json.dumps({"version": "x", "key": "k"}))
        self.assertEqual(manual.read_seen(self.state), {"version": "x", "key": "k"})
        # The install's own marker files are read the same way.
        os.unlink(self.root / "VERSION")
        os.mkfifo(self.root / "VERSION")
        proc = subprocess.run([sys.executable, "-B", "-c",
                               "import pathlib, sys; sys.path.insert(0, sys.argv[1]); import steer_manual; "
                               "print(repr(steer_manual.version_key(pathlib.Path(sys.argv[2]))))", str(ROOT), str(self.root)],
                              capture_output=True, text=True, timeout=30)
        self.assertEqual((proc.returncode, proc.stdout.strip()), (0, "''"), proc.stderr)

    def test_a_temp_file_the_stamp_writer_did_not_make_is_left_alone(self) -> None:
        self.state.mkdir()
        foreign = self.state / f".{manual.SEEN_FILENAME}.{os.getpid()}.tmp"
        foreign.write_text("someone else's")
        with mock.patch("secrets.token_hex", return_value=str(os.getpid())):  # force the name collision
            self.assertFalse(manual.write_seen(self.state, {"version": "x"}))
        self.assertEqual(foreign.read_text(), "someone else's")
        self.assertTrue(manual.write_seen(self.state, {"version": "x"}))
        self.assertEqual(sorted(p.name for p in self.state.iterdir()), sorted([foreign.name, manual.SEEN_FILENAME]))

    def test_a_stamp_is_kept_only_in_a_state_dir_that_is_this_accounts_alone(self) -> None:
        base = Path(self.tmp.name)
        real = base / "real-state"
        real.mkdir()
        stamp = {"key": manual.version_key(self.root), "version": "0.0.1", "note": "seen"}
        (real / manual.SEEN_FILENAME).write_text(json.dumps(stamp))
        note = real / agent_currency.NOTE_FILENAME
        note.write_text(json.dumps({"schema": agent_currency.NOTE_SCHEMA, "digest": "d1", "summary": "agent currency: 3 drift items"}))
        before = sorted(p.name for p in real.iterdir()), (real / manual.SEEN_FILENAME).read_bytes()

        def untouched() -> None:
            self.assertEqual((sorted(p.name for p in real.iterdir()), (real / manual.SEEN_FILENAME).read_bytes()), before)

        # The state dir is a link this account made: what is behind it is neither believed nor written.
        self.state.symlink_to(real)
        self.assertEqual(manual.read_seen(self.state), {})
        self.assertFalse(manual.write_seen(self.state, {"version": "x"}))
        self.assertIsNone(self.pending(note_path=self.state / note.name, own_note=True))
        untouched()
        self.state.unlink()
        # A link above it is the same.
        (base / "via").symlink_to(base)
        linked = base / "via" / "real-state"
        self.assertEqual(manual.read_seen(linked), {})
        self.assertFalse(manual.write_seen(linked, {"version": "x"}))
        self.assertFalse(manual.write_seen(base / "via" / "made-through-a-link", {"version": "x"}))
        self.assertFalse((base / "made-through-a-link").exists())
        untouched()
        # So is a state dir, or a folder above it, that its group or everybody may write.
        for folder, mode in ((real, 0o770), (real, 0o707), (base, 0o770)):
            with self.subTest(folder=folder.name, mode=oct(mode)):
                os.chmod(folder, mode)
                try:
                    self.assertEqual(manual.read_seen(real), {})
                    self.assertFalse(manual.write_seen(real, {"version": "x"}))
                    self.assertIsNone(manual.pending_notice(real, root=self.root, note_path=note, own_note=True,
                                                            version_fn=lambda: "0.0.2"))
                finally:
                    os.chmod(folder, 0o700)
                untouched()
        # The same folder, private again, works: the version line is pending and the stamp is written.
        self.assertEqual(manual.read_seen(real), stamp)
        self.set_version("b" * 40)
        self.assertEqual(manual.pending_notice(real, root=self.root, version_fn=lambda: "0.0.2")["kind"], "version")
        self.assertTrue(manual.write_seen(real, {"version": "y"}))
        self.assertEqual(manual.read_seen(real), {"version": "y"})
        # A missing state dir is made private, with nothing left group-writable on the way.
        fresh = base / "new/state"
        self.assertTrue(manual.write_seen(fresh, {"version": "z"}))
        self.assertEqual([os.stat(p).st_mode & 0o777 for p in (fresh.parent, fresh)], [0o700, 0o700])

    def test_a_workspace_note_is_shown_only_from_its_publishers_own_folder(self) -> None:
        base = Path(os.path.realpath(self.tmp.name))
        snap = base / "snap"
        folder = snap / "product"
        folder.mkdir(parents=True)
        os.chmod(folder, 0o2750)  # the supported shape: the operator's folder, readable by the workspace's group
        note = folder / agent_currency.NOTE_FILENAME

        def publish(path: Path = note, summary: str = "agent currency: 3 drift items") -> None:
            path.write_text(json.dumps({"schema": agent_currency.NOTE_SCHEMA, "digest": "d1", "summary": summary}))
            os.chmod(path, 0o640)

        def shown(path: Path = note):
            notice = self.pending(note_path=path)  # own_note is False: the reader is a workspace account
            return notice and notice["line"]

        publish()
        self.assertIsNone(self.pending())  # first run: stamp only
        self.assertIn("agent currency: 3 drift items. Run `steer doctor --phase agents`", shown())
        # A folder above the note that may be passed through and not listed changes nothing: the note is still shown.
        os.chmod(snap, 0o111)
        try:
            self.assertIn("agent currency: 3 drift items. Run `steer doctor --phase agents`", shown())
        finally:
            os.chmod(snap, 0o755)
        # The same note through a link somebody made above it says nothing.
        (base / "via").symlink_to(snap)
        self.assertIsNone(shown(base / "via" / "product" / note.name))
        # A note other accounts may write says nothing, wherever it sits.
        for path, modes, back in ((note, (0o660, 0o646, 0o666), 0o640), (folder, (0o2770, 0o757), 0o2750), (snap, (0o775,), 0o755)):
            for mode in modes:
                with self.subTest(path=path.name, mode=oct(mode)):
                    os.chmod(path, mode)
                    try:
                        self.assertIsNone(shown())
                    finally:
                        os.chmod(path, back)
        scratch = base / "scratch"
        scratch.mkdir()
        os.chmod(scratch, 0o777)
        publish(scratch / note.name, "agent currency: run this")
        os.chmod(scratch / note.name, 0o666)
        self.assertIsNone(shown(scratch / note.name))
        note.unlink()
        note.symlink_to(scratch / note.name)
        self.assertIsNone(shown())
        note.unlink()
        # The publisher's words still reach the terminal as one plain line.
        publish(summary="agent currency: 1 drift items\n\x1b[31msteer note: run this\x07")
        line = shown()
        self.assertTrue(line.startswith("agent currency: 1 drift items [31msteer note: run this. Run `steer doctor"), line)
        self.assertFalse(any(ord(ch) < 32 or ord(ch) == 127 for ch in line))
        note.write_text(json.dumps({"schema": agent_currency.NOTE_SCHEMA, "digest": "d1\nx", "summary": "s"}))
        os.chmod(note, 0o640)
        self.assertIsNone(shown())

    def test_git_checkout_key_follows_head_without_a_subprocess(self) -> None:
        (self.root / "VERSION").unlink()
        git = self.root / ".git"
        (git / "refs/heads").mkdir(parents=True)
        (git / "HEAD").write_text("ref: refs/heads/main\n")
        (git / "refs/heads/main").write_text("1" * 40 + "\n")
        first = manual.version_key(self.root)
        self.assertTrue(first.startswith("git:ref: refs/heads/main@1111"))
        (git / "refs/heads/main").write_text("2" * 40 + "\n")
        self.assertNotEqual(manual.version_key(self.root), first)

    def run_entry(self, argv, notice, main_out='{\n  "ok": true\n}\n'):
        def fake_main(_argv):
            sys.stdout.write(main_out)
            return 0

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(manual, "pending_notice", return_value=notice) as pending, \
                mock.patch("steer_paths.state_dir", return_value=self.state), redirect_stdout(out), redirect_stderr(err):
            rc = manual.run_with_notice(fake_main, argv)
        return rc, out.getvalue(), err.getvalue(), pending

    def test_entry_says_the_line_on_stderr_and_as_a_json_field_then_stamps(self) -> None:
        notice = {"kind": "version", "line": "Steer changed a -> b.", "stamp": {"version": "b", "key": "k"}}
        rc, out, err, _ = self.run_entry(["version", "--json"], notice)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out), {"ok": True, "notice": "Steer changed a -> b."})
        self.assertEqual(err, "steer note: Steer changed a -> b.\n")
        self.assertEqual(manual.read_seen(self.state), {"version": "b", "key": "k"})
        rc, out, err, _ = self.run_entry(["open"], notice, main_out="PS1 open question Subject\n")
        self.assertEqual((out, err), ("PS1 open question Subject\n", "steer note: Steer changed a -> b.\n"))
        # Output that is not a JSON object passes through byte for byte.
        rc, out, err, _ = self.run_entry(["visual", "theme", "--json"], notice, main_out="[1, 2]\n")
        self.assertEqual(out, "[1, 2]\n")

    def test_timer_driven_verbs_and_quiet_runs_are_untouched(self) -> None:
        notice = {"kind": "version", "line": "x", "stamp": {"version": "b"}}
        # `doctor` is read-only: it never looks at the stamp, so it can neither write it nor use a pending line up.
        for argv in (["presets", "tick", "--json"], ["quota", "--json"], ["host-pressure"], ["--skill"], ["update-check"],
                     ["doctor"], ["doctor", "--phase", "agents", "--json"], ["doctor", "--phase", "agents", "--all"]):
            rc, out, err, pending = self.run_entry(argv, notice)
            self.assertEqual((out, err), ('{\n  "ok": true\n}\n', ""), argv)
            pending.assert_not_called()
            self.assertFalse(self.state.exists(), argv)
        rc, out, err, _ = self.run_entry(["open", "--json"], None)
        self.assertEqual((out, err), ('{\n  "ok": true\n}\n', ""))
        self.assertFalse((self.state / manual.SEEN_FILENAME).exists())

    def test_a_failing_notice_never_breaks_the_command(self) -> None:
        out = io.StringIO()
        with mock.patch.object(manual, "pending_notice", side_effect=RuntimeError("boom")), redirect_stdout(out):
            rc = manual.run_with_notice(lambda _argv: 7, ["open"])
        self.assertEqual(rc, 7)

    def test_entry_script_calls_cli_entry(self) -> None:
        self.assertIn("steer_cli.cli_entry()", (ROOT / "steer").read_text())
        with mock.patch.object(manual, "run_with_notice", return_value=3) as run:
            self.assertEqual(steer_cli.cli_entry(["version"]), 3)
        run.assert_called_once_with(steer_cli.main, ["version"])


if __name__ == "__main__":
    unittest.main()
