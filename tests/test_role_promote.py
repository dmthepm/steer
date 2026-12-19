"""`steer role promote`: one durable correction becomes a standing rule in role.md, through a 1-tap Decision."""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import os
import stat
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import desk_d
import role_contract
import steer_cli
from test_role_contract import ROLE, role_md, write_role

RULE = "Run the dry run before every production deploy"


JARGON = ("role.md", "--", "expected-sha", "sha256", "digest", ROLE, "lines:", "promote rule", "section:")


def assert_plain(test: unittest.TestCase, card: dict) -> None:
    """Every word the operator reads is plain English: no file name, flag, role id, line count or hex digest."""
    shown = [str(card.get(k) or "") for k in ("subject", "body", "context", "proof")]
    shown += [str(o.get(k) or "") for o in card.get("options") or [] for k in ("label", "detail")]
    for text in shown:
        for word in JARGON:
            test.assertNotIn(word, text.lower(), text)
        test.assertNotRegex(text, r"[0-9a-f]{8,}", text)


def role_text(path: Path) -> str:
    return (path / ROLE / "role.md").read_text(encoding="utf-8")


class _RoleDir(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "roles"
        write_role(self.root)

    def plan(self, rule: str = RULE, **kw):
        return role_contract.plan_rule_promotion(self.root, ROLE, rule, **kw)


class PlanTests(_RoleDir):
    def test_a_missing_section_is_created_at_the_end_and_nothing_is_written(self) -> None:
        before = role_text(self.root)
        plan = self.plan()
        self.assertEqual(role_text(self.root), before, "planning never writes")
        self.assertTrue(plan["updated_text"].endswith(f"\n\n## Standing rules\n- {RULE}\n"))
        self.assertEqual(plan["updated_text"][:len(before.rstrip())], before.rstrip())
        self.assertEqual((plan["role"], plan["section"], plan["rule"]), (ROLE, "Standing rules", RULE))
        self.assertEqual(plan["before_lines"], len(before.splitlines()))
        self.assertEqual(plan["after_lines"], plan["before_lines"] + 3)
        self.assertEqual((plan["before_bytes"], plan["after_bytes"]),
                         (len(before.encode()), len(plan["updated_text"].encode())))
        self.assertEqual(plan["base_sha256"], hashlib.sha256(before.encode()).hexdigest())
        self.assertEqual(plan["path"], str(self.root / ROLE / "role.md"))

    def test_an_existing_section_gets_the_rule_at_the_end_of_its_block(self) -> None:
        text = role_md(extra="").replace("## Definition of done",
                                         "## Standing rules\n- Never skip review.\n\n## Definition of done")
        (self.root / ROLE / "role.md").write_text(text)
        updated = self.plan(section="standing  RULES")["updated_text"].splitlines()
        at = updated.index("## Standing rules")
        self.assertEqual(updated[at:at + 4], ["## Standing rules", "- Never skip review.", f"- {RULE}", ""])
        self.assertEqual(updated[at + 4], "## Definition of done", "inserted before the next heading")
        self.assertEqual(updated.count("## Standing rules"), 1)

    def test_a_subheading_stays_inside_the_section_block(self) -> None:
        (self.root / ROLE / "role.md").write_text(role_md() + "\n## Standing rules\n- First.\n### Deploys\n- Second.\n")
        updated = self.plan()["updated_text"]
        self.assertTrue(updated.endswith(f"### Deploys\n- Second.\n- {RULE}\n"))

    def test_duplicates_are_refused_whatever_their_case_spacing_or_full_stop(self) -> None:
        (self.root / ROLE / "role.md").write_text(role_md() + f"\n## Standing rules\n- {RULE}.\n")
        for again in (RULE, RULE.upper(), "  run the DRY run  before every production deploy ", f"- {RULE}"):
            with self.assertRaisesRegex(role_contract.RoleError, "already has this rule"):
                self.plan(again)
        with self.assertRaisesRegex(role_contract.RoleError, "already has this rule"):
            self.plan("No force pushes")  # an authority limit bullet counts too

    def test_rule_and_section_must_be_one_safe_line(self) -> None:
        for bad in ("", "   ", "two\nlines", "tab\there", "bell\x07", "x" * 241, "sep arator"):
            with self.assertRaisesRegex(role_contract.RoleError, "the rule must be"):
                self.plan(bad)
        self.assertEqual(self.plan("x" * 240)["rule"], "x" * 240)
        for bad in ("", "# Rules", "a\nb", "y" * 61):
            with self.assertRaisesRegex(role_contract.RoleError, "the section must be"):
                self.plan(section=bad)
        for field in ("Work window", "wake", "Mandate", "Role"):
            with self.assertRaisesRegex(role_contract.RoleError, "contract field"):
                self.plan(section=field)

    def test_a_broken_or_unknown_role_is_refused(self) -> None:
        with self.assertRaisesRegex(role_contract.RoleError, "invalid role id"):
            role_contract.plan_rule_promotion(self.root, "Bad Role", RULE)
        with self.assertRaisesRegex(role_contract.RoleError, "Check ops-missing handoff"):
            role_contract.plan_rule_promotion(self.root, "ops-missing", RULE)
        write_role(self.root, "ops-other", named="ops-someone")
        with self.assertRaisesRegex(role_contract.RoleError, "names another role"):
            role_contract.plan_rule_promotion(self.root, "ops-other", RULE)

    def test_the_contract_line_cap_is_never_crossed(self) -> None:
        text = role_md()
        pad = role_contract.ROLE_LINE_BUDGET - len(text.splitlines()) - 2
        (self.root / ROLE / "role.md").write_text(text + "## Notes\n" + "- note\n" * pad)
        self.assertEqual(self.plan(section="Notes")["after_lines"], role_contract.ROLE_LINE_BUDGET)
        with self.assertRaisesRegex(role_contract.RoleError, "would break the role contract.*line budget"):
            self.plan()  # a new section needs three more lines


class ApplyTests(_RoleDir):
    def apply(self, rule: str = RULE, **kw):
        return role_contract.apply_rule_promotion(self.root, ROLE, rule, **kw)

    def test_apply_writes_atomically_as_0600_and_reads_back_clean(self) -> None:
        os.chmod(self.root / ROLE / "role.md", 0o600)
        plan = self.plan()
        res = self.apply(expected_sha256=plan["base_sha256"][:12].upper())
        self.assertTrue(res["applied"])
        self.assertNotIn("updated_text", res)
        self.assertEqual(role_text(self.root), plan["updated_text"])
        self.assertEqual(res["sha256"], hashlib.sha256(plan["updated_text"].encode()).hexdigest())
        self.assertEqual(stat.S_IMODE(os.stat(self.root / ROLE / "role.md").st_mode), 0o600)
        self.assertEqual(sorted(os.listdir(self.root / ROLE)), ["checkpoint.md", "role.md"], "no temp file is left")
        role = role_contract.read_role(self.root, ROLE)
        self.assertEqual(role["problems"], [])
        self.assertIn(RULE.lower(), role["role"]["standing rules"].lower())
        with self.assertRaisesRegex(role_contract.RoleError, "already has this rule"):
            self.apply()

    def test_apply_refuses_when_role_md_drifted_since_the_proposal(self) -> None:
        plan = self.plan()
        path = self.root / ROLE / "role.md"
        path.write_text(path.read_text() + "\n## Notes\n- edited by hand\n")
        drifted = path.read_text()
        with self.assertRaisesRegex(role_contract.RoleError, "changed since the promotion was proposed"):
            self.apply(expected_sha256=plan["base_sha256"])
        self.assertEqual(path.read_text(), drifted)
        for bad in ("abc", "z" * 12, "0" * 65):
            with self.assertRaisesRegex(role_contract.RoleError, "12-64 hex digits"):
                self.apply(expected_sha256=bad)

    def test_a_change_during_the_write_is_refused(self) -> None:
        real = role_contract._read_file
        calls = []

        def racing(dir_fd, name, uid):
            calls.append(name)
            if len(calls) == 4:  # the re-read just before the replace
                (self.root / ROLE / "role.md").write_text(role_md() + "\n## Notes\n- raced\n")
            return real(dir_fd, name, uid)

        with mock.patch.object(role_contract, "_read_file", side_effect=racing):
            with self.assertRaisesRegex(role_contract.RoleError, "changed while the promotion was written"):
                self.apply()
        self.assertIn("- raced", role_text(self.root))
        self.assertEqual(sorted(os.listdir(self.root / ROLE)), ["checkpoint.md", "role.md"])


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "roles"
        write_role(self.root)
        self.db = self.base / "desk.db"
        self.d = desk_d.DeskDaemon(self.db, now_fn=lambda: dt.datetime.now(dt.timezone.utc))
        self.addCleanup(self.d.close)
        patcher = mock.patch.dict(os.environ, {role_contract.ROLES_ENV: str(self.root)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def cli(self, *argv: str):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), mock.patch("steer_cli._stamp_provider"):
            rc = steer_cli.main(["role", "promote", ROLE, "--rule", RULE, *argv],
                                override_user=steer_cli.OPERATOR_USERNAME, snapshot_base_dir=self.base / "snaps")
        return rc, out.getvalue(), err.getvalue()

    def items(self):
        return self.d.conn.execute("SELECT code, kind, status, subject, body, context, options_json, decision_id "
                                   "FROM items ORDER BY id").fetchall()

    def test_dry_run_builds_one_decision_without_paths_or_sending(self) -> None:
        before = role_text(self.root)
        rc, out, err = self.cli("--dry-run", "--json", "--owner", "ops", "--db", str(self.db))
        self.assertEqual(rc, 0, err)
        res = json.loads(out)
        card = res["card"]
        self.assertTrue(res["dry_run"])
        self.assertEqual(card["subject"], "Remember this rule for Ops Builder?")
        self.assertEqual(card["body"], f"\u201c{RULE}\u201d \u2014 Save this so Ops Builder remembers it in every future "
                                       "session, not just this chat.")
        self.assertEqual(card["context"], f"## Rule\n> {RULE}\n\n## Applies to\n- Agent: Ops Builder\n"
                                          "- Category: Standing rules")
        self.assertEqual([(o["key"], o["label"], o["detail"], o.get("recommended", False)) for o in card["options"]], [
            ("A", "Save as a standing rule", "Remember this in every future session", True),
            ("B", "Apply across the whole team", "Promote to the workspace or shared playbook instead", False),
            ("C", "Just this once", "Keep as a one-off and leave standing rules unchanged", False)])
        assert_plain(self, card)
        self.assertEqual(card["promotion"], {"role": ROLE, "role_label": "Ops Builder", "section": "Standing rules",
                                             "rule": RULE, "base_sha256": res["promotion"]["base_sha256"]})
        self.assertNotIn(str(self.base), json.dumps(card), "no local path on the card")
        self.assertNotIn("updated_text", res["promotion"])
        self.assertEqual((self.items(), role_text(self.root)), ([], before))

    def test_send_dispatches_the_decision_to_the_local_desk(self) -> None:
        rc, out, err = self.cli("--send", "--owner", "ops", "--db", str(self.db))
        self.assertEqual(rc, 0, err)
        rows = self.items()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["kind"], rows[0]["status"], rows[0]["subject"]),
                         ("question", "open", "Remember this rule for Ops Builder?"))
        self.assertEqual(out.strip(), f"OK sent {rows[0]['code']} (new)")
        self.assertNotIn("## Standing rules", role_text(self.root), "proposing never writes role.md")

    def test_a_refused_promotion_never_sends(self) -> None:
        (self.root / ROLE / "role.md").write_text(role_md() + f"\n## Standing rules\n- {RULE}\n")
        rc, _out, err = self.cli("--send", "--owner", "ops", "--db", str(self.db))
        self.assertEqual(rc, 1)
        self.assertIn("role promote refused: role.md already has this rule", err)
        self.assertEqual(self.items(), [])
        rc, _out, err = self.cli("--expected-sha", "0" * 12, "--dry-run")
        self.assertEqual(rc, 1)
        self.assertIn("add --apply", err)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.cli("--apply", "--send")

    def test_apply_writes_role_md_and_closes_the_answered_decision_with_proof(self) -> None:
        rc, out, err = self.cli("--send", "--json", "--owner", "ops", "--db", str(self.db))
        self.assertEqual(rc, 0, err)
        sent = json.loads(out)
        code = sent["delivery"]["result"]["code"]
        sha = sent["promotion"]["base_sha256"][:12]
        self.d.decide_item(code, "option", "A: Add rule")
        rc, out, err = self.cli("--apply", "--expected-sha", sha, "--closes", code, "--owner", "ops", "--db", str(self.db))
        self.assertEqual(rc, 0, err)
        lines = sent["promotion"]["before_lines"]
        self.assertEqual(out.splitlines(), [
            f"OK added rule to {ROLE} role.md under Standing rules ({lines} -> {lines + 3} lines)",
            f"OK {code} closed with proof"])
        self.assertTrue(role_text(self.root).endswith(f"## Standing rules\n- {RULE}\n"))
        import deck_views

        ledger = deck_views.load_owed(self.d.conn, now_dt=dt.datetime.now(dt.timezone.utc), owner="ops")
        self.assertNotIn(code, [r.get("code") for r in ledger["owed"]])
        closed = [r for r in ledger["closed_24h"] if r.get("code") == code]
        self.assertEqual(len(closed), 1, ledger["closed_24h"])
        self.assertIn("Saved the standing rule for Ops Builder under Standing rules", json.dumps(closed[0]))
        assert_plain(self, {"proof": closed[0]["proof"]})
        self.assertNotIn(str(self.base), json.dumps(closed[0]))

    def test_apply_with_a_stale_digest_writes_nothing_and_closes_nothing(self) -> None:
        rc, out, err = self.cli("--send", "--json", "--owner", "ops", "--db", str(self.db))
        self.assertEqual(rc, 0, err)
        code = json.loads(out)["delivery"]["result"]["code"]
        self.d.decide_item(code, "option", "A: Add rule")
        # Mutate role.md after proposal so the card's bound digest no longer matches.
        (self.root / ROLE / "role.md").write_text(role_md() + "\n## Notes\n- edited\n")
        rc, out, err = self.cli("--apply", "--closes", code, "--owner", "ops", "--db", str(self.db), "--json")
        self.assertEqual(rc, 1)
        self.assertIn("changed since the promotion was proposed", json.loads(out)["error"])
        self.assertNotIn("## Standing rules", role_text(self.root))

    def test_apply_requires_an_approved_a_decision_bound_to_the_exact_promotion(self) -> None:
        rc, out, err = self.cli("--send", "--json", "--owner", "ops", "--db", str(self.db))
        self.assertEqual(rc, 0, err)
        sent = json.loads(out)
        code = sent["delivery"]["result"]["code"]
        sha = sent["promotion"]["base_sha256"][:12]
        # Missing --closes is refused before any write.
        rc, out, _ = self.cli("--apply", "--expected-sha", sha, "--owner", "ops", "--db", str(self.db), "--json")
        self.assertEqual(rc, 1)
        self.assertIn("requires --closes", json.loads(out)["error"])
        # Pending (unanswered) Decision is refused before any write.
        rc, out, _ = self.cli("--apply", "--closes", code, "--owner", "ops", "--db", str(self.db), "--json")
        self.assertEqual(rc, 1)
        self.assertIn("pending operator approval", json.loads(out)["error"])
        self.assertNotIn("## Standing rules", role_text(self.root))
        # Option B or C refusal leaves role.md untouched.
        self.d.decide_item(code, "option", "C: Keep as one-off only")
        rc, out, _ = self.cli("--apply", "--closes", code, "--owner", "ops", "--db", str(self.db), "--json")
        self.assertEqual(rc, 1)
        self.assertIn("not approved with option A", json.loads(out)["error"])
        self.assertNotIn("## Standing rules", role_text(self.root))
        # Send a second card and approve A, then try applying a different rule or section -> refused.
        rc, out, err = self.cli("--send", "--json", "--owner", "ops", "--db", str(self.db))
        self.assertEqual(rc, 0, err)
        code2 = json.loads(out)["delivery"]["result"]["code"]
        self.d.decide_item(code2, "option", "A: Add rule")
        out_diff, err_diff = io.StringIO(), io.StringIO()
        with redirect_stdout(out_diff), redirect_stderr(err_diff), mock.patch("steer_cli._stamp_provider"):
            rc = steer_cli.main(["role", "promote", ROLE, "--rule", "A totally different rule.", "--apply",
                                 "--closes", code2, "--owner", "ops", "--db", str(self.db), "--json"],
                                override_user=steer_cli.OPERATOR_USERNAME, snapshot_base_dir=self.base / "snaps")
        self.assertEqual(rc, 1)
        self.assertIn("different role, section or rule", json.loads(out_diff.getvalue())["error"])
        self.assertNotIn("A totally different rule.", role_text(self.root))

    def test_apply_reports_partial_outcome_when_closure_fails_after_write(self) -> None:
        rc, out, err = self.cli("--send", "--json", "--owner", "ops", "--db", str(self.db))
        self.assertEqual(rc, 0, err)
        code = json.loads(out)["delivery"]["result"]["code"]
        self.d.decide_item(code, "option", "A: Add rule")
        with mock.patch.object(steer_cli, "handle_done", side_effect=steer_cli.SteerError("desk busy")):
            rc, out, err = self.cli("--apply", "--closes", code, "--owner", "ops", "--db", str(self.db))
        self.assertEqual(rc, 1)
        self.assertIn("PARTIAL: added rule to", out)
        self.assertIn("desk busy", out)
        self.assertIn(f"steer done {code} --proof", out)
        self.assertTrue(role_text(self.root).endswith(f"## Standing rules\n- {RULE}\n"))

    def test_isolated_workspace_apply_verifies_exported_snapshot_binding(self) -> None:
        import inbox_sync
        import steer_config

        local = steer_config.get_config()["local_owner"]
        biz = next(k for k in desk_d.OWNERS if k != local and inbox_sync.SNAPSHOT_BUSINESS_RE.fullmatch(k))
        snap_base = self.base / "snaps"
        snap_base.mkdir(mode=0o755, exist_ok=True)
        (snap_base / biz).mkdir(mode=0o750, exist_ok=True)

        rc, out, err = self.cli("--send", "--json", "--owner", biz, "--db", str(self.db))
        self.assertEqual(rc, 0, err)
        code = json.loads(out)["delivery"]["result"]["code"]
        inbox_sync.export_business_card_snapshots(self.d, snap_base)

        def run_biz(*argv: str):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err), \
                    mock.patch("steer_cli._stamp_provider"), \
                    mock.patch.object(steer_cli, "handle_done", return_value={"ok": True, "code": code, "decision": "queued"}):
                rc = steer_cli.main(["role", "promote", ROLE, "--rule", RULE, *argv],
                                    override_user=f"{biz}-agent", snapshot_base_dir=snap_base)
            return rc, out.getvalue(), err.getvalue()

        # Pending card in snapshot is refused before any write.
        rc, out, _ = run_biz("--apply", "--closes", code, "--json")
        self.assertEqual(rc, 1)
        self.assertIn("pending operator approval", json.loads(out)["error"])
        self.assertNotIn("## Standing rules", role_text(self.root))

        # Confirmed A reply exported to snapshot authorizes the write for the isolated workspace caller.
        self.d.decide_item(code, "option", "A: Add rule")
        now_iso = desk_d.iso_utc(dt.datetime.now(dt.timezone.utc))
        row = self.d.conn.execute("SELECT id FROM items WHERE code=?", (code,)).fetchone()
        self.d.conn.execute("UPDATE items SET status='delivered' WHERE id=?", (row["id"],))
        self.d.conn.execute("UPDATE deliveries SET status='delivered', delivered_at=? WHERE item_id=?", (now_iso, row["id"]))
        self.d.conn.commit()
        inbox_sync.export_business_card_snapshots(self.d, snap_base)
        rc, out, err = run_biz("--apply", "--closes", code, "--json")
        self.assertEqual(rc, 0, err)
        self.assertTrue(json.loads(out)["ok"])
        self.assertTrue(role_text(self.root).endswith(f"## Standing rules\n- {RULE}\n"))

    def test_unrelated_question_with_crafted_context_and_a_reply_is_refused(self) -> None:
        plan = role_contract.plan_rule_promotion(self.root, ROLE, RULE)
        promo_card = role_contract.promotion_card(steer_cli.promotion_binding_for(plan, "Ops Builder"))
        ask = steer_cli.build_parser().parse_args([
            "ask", "--subject", "Approve deploy to staging?",
            "--body", "Ready to deploy the staged build.",
            "--context", promo_card["context"],
            "--opt", "A:Approve staging deploy|Ship to staging|rec",
            "--opt", "B:Hold|Wait until tomorrow",
            "--owner", "ops", "--db", str(self.db), "--send",
        ])
        with mock.patch("steer_cli._stamp_provider"):
            res = steer_cli.handle_ask_or_notice(
                ask, kind="question", caller_user=steer_cli.OPERATOR_USERNAME, caller_biz=None,
            )
        code = res["delivery"]["result"]["code"]
        self.d.decide_item(code, "option", "A: Approve staging deploy")
        rc, out, _ = self.cli("--apply", "--closes", code, "--owner", "ops", "--db", str(self.db), "--json")
        self.assertEqual(rc, 1)
        self.assertIn("not a verified promotion Decision card", json.loads(out)["error"])
        self.assertNotIn("## Standing rules", role_text(self.root))


if __name__ == "__main__":
    unittest.main()
