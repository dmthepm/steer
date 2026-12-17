"""The optional owed ledger in checkpoint.md, the bounded focus digest, and `steer role digest` for session hooks."""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import desk_d
import role_contract
import steer_cli
from test_role_contract import ROLE, role_md, write_role

LEDGER = """# Checkpoint: ops-builder

- Role: ops-builder
- Task: OPS-12

## Notes

- not owed | x | y | Z1

## Owed

- Send the export report | ops-lead | 2026-12-18 | HS12
- Review the plan | security
- Tidy notes
- none
- Ship it | me | soon | D7 | extra | pipes
plain line under the heading is not a row
"""


class OwedLedgerTests(unittest.TestCase):
    def test_a_checkpoint_without_the_section_owes_nothing(self) -> None:
        self.assertEqual(role_contract.parse_owed(""), [])
        self.assertEqual(role_contract.parse_owed("# Checkpoint: x\n\n- Role: x\n- Task: none\n"), [])
        self.assertEqual(role_contract.parse_owed("- Owed: none\n- Task: x\n"), [])

    def test_rows_take_one_to_four_pipe_separated_parts(self) -> None:
        rows = role_contract.parse_owed(LEDGER)
        self.assertEqual(rows, [
            {"what": "Send the export report", "owner": "ops-lead", "due": "2026-12-18", "code": "HS12"},
            {"what": "Review the plan", "owner": "security", "due": "", "code": ""},
            {"what": "Tidy notes", "owner": "", "due": "", "code": ""},
            {"what": "Ship it", "owner": "me", "due": "soon", "code": "D7 | extra | pip"},
        ])

    def test_a_bare_owed_field_opens_an_indented_list(self) -> None:
        text = "- Role: x\n- Owed:\n  - Report | lead | today | A1\n  * Check logs\n- Task: T1\n  - not owed\n"
        self.assertEqual([r["what"] for r in role_contract.parse_owed(text)], ["Report", "Check logs"])
        self.assertEqual(role_contract.parse_owed(text)[0]["code"], "A1")

    def test_controls_bidi_and_separators_are_stripped_and_rows_capped(self) -> None:
        text = "## Owed\n- Pay\x1b[31m the ‮B ill​ | ow\x00ner | to day | C\x7f9\n"
        row = role_contract.parse_owed(text)[0]
        self.assertEqual(row, {"what": "Pay [31m the B ill", "owner": "ow ner", "due": "to day", "code": "C 9"})
        many = "## Owed\n" + "".join(f"- item {i}\n" for i in range(40))
        self.assertEqual(len(role_contract.parse_owed(many)), role_contract.OWED_MAX)
        long_row = role_contract.parse_owed("## Owed\n- " + "w" * 900 + " | " + "o" * 90 + "\n")[0]
        self.assertEqual((len(long_row["what"]), len(long_row["owner"])), (160, 40))

    def test_read_role_adds_owed_and_old_checkpoints_stay_valid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "roles"
            write_role(root)
            role = role_contract.read_role(root, ROLE)
            self.assertEqual((role["problems"], role["owed"]), ([], []))
            write_role(root, owed=["Send the report | lead | 2026-12-18 | HS12", "  ", "Tidy\nnotes"])
            role = role_contract.read_role(root, ROLE)
            self.assertEqual(role["problems"], [])
            self.assertEqual(role["task"], "OPS-12")
            self.assertEqual(role["checkpoint"]["next action"], "Run the dry run")
            self.assertEqual([r["what"] for r in role["owed"]], ["Send the report", "Tidy notes"])

    def test_render_without_owed_is_byte_identical(self) -> None:
        fields = dict(task="T1", result="r", evidence="e", progress="2026-12-07T09:00:00Z", next_action="n",
                      next_check_due="2026-12-07T11:00:00Z")
        expected = ("# Checkpoint: x\n\n- Role: x\n- Task: T1\n- Last verified result: r\n- Evidence: e\n"
                    "- Progress: 2026-12-07T09:00:00Z\n- Next action: n\n- Blocker: none\n- Pause until: none\n"
                    "- Next check due: 2026-12-07T11:00:00Z\n")
        self.assertEqual(role_contract.render_checkpoint("x", **fields), expected)
        self.assertEqual(role_contract.render_checkpoint("x", owed=(), **fields), expected)
        self.assertEqual(role_contract.render_checkpoint("x", owed=["a | b"], **fields),
                         expected + "\n## Owed\n\n- a | b\n")


class FocusDigestTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "roles"
        self.dir = write_role(self.root, owed=["Send the report | lead | 2026-12-18 | HS12", "Tidy notes"])

    def test_the_digest_names_role_priority_task_next_blocker_and_owed(self) -> None:
        self.assertEqual(role_contract.focus_digest(self.root, ROLE), "\n".join([
            f"Role: {ROLE} — Merge approved work and prove it shipped.",
            "Task: OPS-12", "Next: Run the dry run", "Owed: HS12 Send the report (2026-12-18); Tidy notes"]))
        write_role(self.root, task="none", blocker="Waiting on review ‮of HS9")
        digest = role_contract.focus_digest(self.root, ROLE, priority="Finish\x1b the export now")
        self.assertEqual(digest.splitlines()[1:], [
            "Priority: Finish the export now", "Task: none", "Next: Run the dry run", "Blocker: Waiting on review of HS9"])

    def test_only_the_first_clause_of_the_mandate_is_shown(self) -> None:
        text = role_md().replace("Merge approved work and prove it shipped.",
                                 "Keep releases moving; never skip review. Second sentence.")
        write_role(self.root, role_text=text)
        self.assertEqual(role_contract.focus_digest(self.root, ROLE).splitlines()[0], f"Role: {ROLE} — Keep releases moving;")

    def test_the_byte_cap_holds_for_multibyte_text_and_is_clamped(self) -> None:
        big = "\U0001F680é中 " * 200
        write_role(self.root, task="T" + big, next_action=big, blocker=big, owed=[f"{big} | o | d | C{i}" for i in range(1, 17)])
        for limit, cap in ((700, 700), (120, 120), (333, 333), (2000, 2000), (10, 120), (0, 120), (10**6, 2000)):
            digest = role_contract.focus_digest(self.root, ROLE, max_bytes=limit, priority=big)
            size = len(digest.encode("utf-8"))
            self.assertLessEqual(size, cap, limit)
            self.assertGreater(size, cap - 8, limit)
            self.assertNotIn("�", digest)
            self.assertTrue(digest.endswith("…"))
        self.assertLessEqual(len(role_contract.focus_digest(self.root, ROLE).encode("utf-8")), 700)

    def test_custody_and_contract_problems_refuse_the_digest(self) -> None:
        with self.assertRaises(role_contract.RoleError):
            role_contract.focus_digest(self.root, "Not A Role")
        os.chmod(self.dir / "role.md", 0o666)
        with self.assertRaisesRegex(role_contract.RoleError, "writable by group or others"):
            role_contract.focus_digest(self.root, ROLE)
        os.chmod(self.dir / "role.md", 0o600)
        real = self.dir / "real.md"
        os.replace(self.dir / "checkpoint.md", real)
        os.symlink(real, self.dir / "checkpoint.md")
        with self.assertRaisesRegex(role_contract.RoleError, "checkpoint.md is a symlink"):
            role_contract.focus_digest(self.root, ROLE)
        os.unlink(self.dir / "checkpoint.md")
        write_role(self.root, named="someone-else")
        with self.assertRaisesRegex(role_contract.RoleError, "names another role"):
            role_contract.focus_digest(self.root, ROLE)


class RoleDigestCliTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.root = base / "roles"
        self.db = base / "desk.db"
        self.snap = base / "snaps"
        self.biz = sorted(set(steer_cli.ALLOWLISTED_BUSINESSES) & set(steer_cli.ALL_OWNERS))[0]
        write_role(self.root, role_text=role_md(workspace=self.biz), owed=["Send the report | lead | today | HS12"])
        daemon = desk_d.DeskDaemon(self.db)
        daemon.set_team_priority(self.biz, text="Finish the export")
        daemon.close()
        patcher = mock.patch.dict(os.environ, {role_contract.ROLES_ENV: str(self.root)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_cli(self, *argv: str, user: str | None = None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = steer_cli.main(["role", "digest", *argv], override_user=user or steer_cli.OPERATOR_USERNAME,
                                db_path=self.db, snapshot_base_dir=self.snap)
        return rc, out.getvalue(), err.getvalue()

    def expected(self, priority: str = "Finish the export") -> str:
        lines = [f"Role: {ROLE} — Merge approved work and prove it shipped."]
        if priority:
            lines.append(f"Priority: {priority}")
        return "\n".join(lines + ["Task: OPS-12", "Next: Run the dry run", "Owed: HS12 Send the report (today)"])

    def test_text_and_json(self) -> None:
        self.assertEqual(self.run_cli(ROLE), (0, self.expected() + "\n", ""))
        rc, out, _ = self.run_cli(ROLE, "--json")
        self.assertEqual((rc, json.loads(out)), (0, {"ok": True, "role": ROLE, "digest": self.expected(),
                                                     "bytes": len(self.expected().encode("utf-8"))}))
        rc, out, _ = self.run_cli(ROLE, "--max-bytes", "120")
        self.assertEqual(rc, 0)
        self.assertLessEqual(len(out.rstrip("\n").encode("utf-8")), 120)

    def test_hook_formats(self) -> None:
        for fmt in ("claude", "codex"):
            rc, out, _ = self.run_cli(ROLE, "--format", fmt)
            self.assertEqual((rc, json.loads(out)), (0, {"hookSpecificOutput": {
                "hookEventName": "SessionStart", "additionalContext": self.expected()}}))
        rc, out, _ = self.run_cli(ROLE, "--format", "agy")
        self.assertEqual((rc, json.loads(out)), (0, {"injectSteps": [{"systemMessage": {"systemMessage": self.expected()}}]}))

    def test_the_role_can_come_from_the_environment(self) -> None:
        with mock.patch.dict(os.environ, {steer_cli.ROLE_ID_ENV: ROLE}):
            self.assertEqual(self.run_cli()[:2], (0, self.expected() + "\n"))
        with mock.patch.dict(os.environ, {steer_cli.ROLE_ID_ENV: ""}):
            self.assertEqual(self.run_cli("--format", "claude")[:2], (0, "{}\n"))
            rc, _, err = self.run_cli()
            self.assertEqual(rc, 1)
            self.assertIn("STEER_ROLE_ID", err)

    def test_a_broken_role_never_breaks_a_hook_unless_strict(self) -> None:
        os.chmod(self.root / ROLE / "checkpoint.md", 0o666)
        for role in (ROLE, "missing-role", "Bad Name"):
            for fmt in ("claude", "codex", "agy"):
                self.assertEqual(self.run_cli(role, "--format", fmt), (0, "{}\n", ""), (role, fmt))
                rc, out, err = self.run_cli(role, "--format", fmt, "--strict")
                self.assertEqual((rc, out), (1, ""), (role, fmt))
                self.assertIn("steer error:", err)
            rc, out, err = self.run_cli(role)
            self.assertEqual((rc, out), (1, ""))
        rc, out, _ = self.run_cli("missing-role", "--json")
        self.assertEqual((rc, json.loads(out)), (1, {"ok": False, "error": "missing-role: its directory is missing"}))
        # Anything unexpected inside the digest is also swallowed by a hook format.
        os.chmod(self.root / ROLE / "checkpoint.md", 0o600)
        with mock.patch.object(role_contract, "focus_digest", side_effect=RuntimeError("boom")):
            self.assertEqual(self.run_cli(ROLE, "--format", "claude"), (0, "{}\n", ""))
            rc, _, err = self.run_cli(ROLE, "--format", "claude", "--strict")
            self.assertEqual(rc, 1)
            self.assertIn("digest unavailable (RuntimeError)", err)

    def test_priority_is_best_effort_and_bound_to_the_roles_workspace(self) -> None:
        os.unlink(self.db)
        self.assertEqual(self.run_cli(ROLE)[:2], (0, self.expected(priority="") + "\n"))
        # A workspace account reads its own snapshot, and only for a role of its own workspace.
        (self.snap / self.biz).mkdir(parents=True)
        (self.snap / self.biz / steer_cli.SNAPSHOT_FILENAME).write_text(
            json.dumps({"business": self.biz, "cards": [],
                        "priority": {"text": "Ship the snapshot fix", "set_at": "2026-12-07T09:00:00Z"}}))
        self.assertEqual(self.run_cli(ROLE, user=f"{self.biz}-agent")[:2], (0, self.expected("Ship the snapshot fix") + "\n"))
        other = next((b for b in sorted(steer_cli.ALLOWLISTED_BUSINESSES) if b != self.biz), None)
        if other is not None:
            (self.snap / other).mkdir()
            (self.snap / other / steer_cli.SNAPSHOT_FILENAME).write_text(
                json.dumps({"business": other, "cards": [],
                            "priority": {"text": "Another team's goal", "set_at": "2026-12-07T09:00:00Z"}}))
            self.assertEqual(self.run_cli(ROLE, user=f"{other}-agent")[:2], (0, self.expected(priority="") + "\n"))


if __name__ == "__main__":
    unittest.main()
