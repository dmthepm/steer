#!/usr/bin/env python3
"""steer_validate.py: one shared stdlib-only validator for the CLI, the gate and the daemon, plus CLI output rules."""

from __future__ import annotations

import ast
import base64
import io
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import desk_d
import inbox_sync
import steer_cli
import steer_validate

# Files the read-only shared release ships next to each other for every agent UID.
SHARED_BUNDLE_FILES = ("steer", "steer_cli.py", "steer_config.py", "steer_paths.py", "steer_setup.py", "steer_validate.py", "steer_quota.py")


def _png(width: int = 32, height: int = 32) -> bytes:
    return steer_validate.PNG_SIG + b"\x00\x00\x00\x0d" + b"IHDR" + struct.pack(">II", width, height) + b"\x08\x06\x00\x00\x00"


def _short_line_context(chars: int) -> str:
    """Scannable context (short bullet lines, no wall of text) of at least `chars` characters."""
    lines, total, i = [], 0, 0
    while total < chars:
        line = f"- Fact {i}: the deploy window and owner are confirmed"
        lines.append(line)
        total += len(line) + 1
        i += 1
    return "\n".join(lines)


class SharedModuleTests(unittest.TestCase):
    def test_validate_is_pure_stdlib_and_imports_no_steer_module(self) -> None:
        tree = ast.parse((ROOT / "steer_validate.py").read_text(encoding="utf-8"))
        roots = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                roots.add(node.module.split(".")[0])
        roots.discard("__future__")
        self.assertTrue(roots, "expected stdlib imports")
        self.assertEqual({r for r in roots if r not in sys.stdlib_module_names}, set())

    def test_cli_gate_and_daemon_share_one_copy_of_every_rule(self) -> None:
        shared = (
            "preflight_card_problem", "parse_card_options", "card_kind", "PREFLIGHT_FIXES",
            "decode_inline_raster_image", "missing_linear_project_link", "validate_action_meta",
        )
        for name in shared:
            self.assertIs(getattr(inbox_sync, name), getattr(steer_validate, name), name)
        for name in ("credential_like_with_urls", "screen_link_url", "LOCAL_PATH_RE", "CARD_CODE_RE",
                     "TOPIC_KEY_RE", "MAX_OUTBOUND_TEXT", "MAX_CONTEXT_TEXT", "MAX_CONTEXT_CODE_BLOCK_CHARS",
                     "MAX_CONTEXT_COPY_BLOCK_CHARS", "COPY_PROSE_FENCE_LANGS", "fenced_block_lang",
                     "fenced_block_limit", "validate_action_meta"):
            self.assertIs(getattr(desk_d, name), getattr(steer_validate, name), name)
        for name in ("preflight_card_problem", "PREFLIGHT_FIXES", "credential_like_with_urls", "CARD_CODE_RE"):
            self.assertIs(getattr(steer_cli, name), getattr(steer_validate, name), name)
        # The deck render cap and the CLI hard cap are one constant.
        self.assertEqual(steer_validate.MAX_CONTEXT_TEXT, 4000)
        self.assertEqual(steer_validate.CONTEXT_WARN_CHARS, 1600)
        # No module keeps a private duplicate of a moved rule.
        for mod in ("steer_cli.py", "inbox_sync.py", "desk_d.py"):
            src = (ROOT / mod).read_text(encoding="utf-8")
            for defn in ("def screen_link_url", "def preflight_card_problem", "def credential_like",
                         "CREDENTIAL_KEYWORD_RE = ", "PREFLIGHT_FIXES = {", "def resolve_operator_theme"):
                self.assertNotIn(defn, src, f"{mod} still defines {defn}")

    def test_shared_bundle_imports_side_by_side_without_daemon_modules(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bundle = Path(td) / "current"
            (bundle / "shared").mkdir(parents=True)
            for name in SHARED_BUNDLE_FILES:
                shutil.copy2(ROOT / name, bundle / name)
            shutil.copy2(ROOT / "shared/design-tokens.json", bundle / "shared/design-tokens.json")
            env = {"HOME": td, "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "STEER_TEST_ISOLATION": "1"}
            probe = (
                "import sys; sys.path.insert(0, sys.argv[1]); import steer_cli, steer_validate; "
                "assert steer_cli.preflight_card_problem is steer_validate.preflight_card_problem; "
                "bad = sorted(m for m in ('desk_d', 'inbox_sync', 'deck_pwa', 'webpush') if m in sys.modules); "
                "assert not bad, bad; print('ok')"
            )
            proc = subprocess.run([sys.executable, "-I", "-c", probe, str(bundle)], capture_output=True, text=True,
                                  timeout=30, env=env, cwd=td)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout.strip(), "ok")
            helped = subprocess.run([sys.executable, "-I", str(bundle / "steer"), "--help"], capture_output=True,
                                    text=True, timeout=30, env=env, cwd=td)
            self.assertEqual(helped.returncode, 0, helped.stderr)
            # Without steer_validate.py beside it the CLI cannot start: the publish manifest must ship it.
            (bundle / "steer_validate.py").unlink()
            broken = subprocess.run([sys.executable, "-I", str(bundle / "steer"), "--help"], capture_output=True,
                                    text=True, timeout=30, env=env, cwd=td)
            self.assertNotEqual(broken.returncode, 0)
            self.assertIn("steer_validate", broken.stderr)


class ValidatePayloadTests(unittest.TestCase):
    def _card(self, **extra):
        card = {"kind": "notice", "subject": "Deploy finished", "body": "All checks are green.", "topic_key": "ops:deploy"}
        card.update(extra)
        return card

    def test_context_budget_tips_over_1600_and_fails_over_4000(self) -> None:
        errors, warnings = steer_cli.validate_card_payload(self._card(context=_short_line_context(1200)))
        self.assertEqual(errors, [])
        self.assertFalse([w for w in warnings if "context is" in w])

        errors, warnings = steer_cli.validate_card_payload(self._card(context=_short_line_context(1700)))
        self.assertEqual(errors, [])
        tip = [w for w in warnings if w.startswith("tip: context is ")]
        self.assertEqual(len(tip), 1, warnings)
        self.assertIn("(>1,600); cards over 1,600 chars get free-text replies 70% of the time", tip[0])
        self.assertIn("move detail to --link or --attach", tip[0])

        errors, _ = steer_cli.validate_card_payload(self._card(context=_short_line_context(4100)))
        self.assertEqual(len([e for e in errors if e.startswith("context-too-long: ")]), 1, errors)
        self.assertIn("hard cap 4,000", errors[0])

    def test_fenced_copy_prose_survives_while_oversized_code_or_unlabeled_fence_bounces(self) -> None:
        # 1,800-char copy-ready email tagged ```copy passes CLI pre-flight, gate pre-flight, and normalize_context intact.
        email_lines = [f"Paragraph {i}: year-end item details and concrete numbers for review." for i in range(28)]
        email_body = "\n".join(email_lines)
        self.assertGreater(len(email_body), 1500)
        copy_ctx = f"## Copy-ready email\n```copy\n{email_body}\n```"
        card = {
            "kind": "action",
            "subject": "Send year-end planning email",
            "body": "Review and send the copy-ready email below.",
            "context": copy_ctx,
            "topic_key": "ops:email",
            "action_meta": {"unblocks": "Gets CPA sign-off", "steps": ["Copy and send email"]},
        }
        errors, _ = steer_cli.validate_card_payload(card)
        self.assertEqual(errors, [], f"```copy email must pass pre-flight: {errors}")
        self.assertIsNone(steer_validate.preflight_card_problem(card, card["subject"], [], False))
        normalized = desk_d.normalize_context(copy_ctx)
        self.assertIn(email_lines[0], normalized)
        self.assertIn(email_lines[-1], normalized)
        self.assertNotIn("Omitted oversized", normalized)

        # Unlabeled ``` or ```python > 1,200 chars bounces at pre-flight with oversized-code-block (never silently gutted).
        for fence in ("```", "```python"):
            bad_ctx = f"## Snippet\n{fence}\n{email_body}\n```"
            bad_card = {**card, "context": bad_ctx}
            self.assertEqual(
                steer_validate.preflight_card_problem(bad_card, bad_card["subject"], [], False),
                "oversized-code-block",
                f"{fence} > 1,200 chars must bounce at pre-flight",
            )
            bad_errs, _ = steer_cli.validate_card_payload(bad_card)
            self.assertTrue(any("oversized-code-block" in e for e in bad_errs), bad_errs)

        # ```copy over 3,500 chars also bounces cleanly with oversized-code-block.
        huge_copy = "\n".join(f"Line {i}: " + ("x" * 60) for i in range(60))
        huge_card = {**card, "context": f"## Huge\n```copy\n{huge_copy}\n```"}
        self.assertEqual(
            steer_validate.preflight_card_problem(huge_card, huge_card["subject"], [], False),
            "oversized-code-block",
        )

    def test_inline_raster_magic_bytes_are_a_hard_error_in_cli_and_gate(self) -> None:
        bad = {"image_b64": base64.b64encode(b"<svg></svg>" * 4).decode(), "image_mime": "image/png"}
        errors, _ = steer_cli.validate_card_payload(self._card(**bad))
        self.assertTrue(any(e.startswith("invalid-image: PNG magic/IHDR signature mismatch") for e in errors), errors)
        with self.assertRaises(ValueError):
            inbox_sync.decode_inline_raster_image(bad)
        good = {"image_b64": base64.b64encode(_png()).decode(), "image_mime": "image/png"}
        errors, _ = steer_cli.validate_card_payload(self._card(**good))
        self.assertEqual([e for e in errors if e.startswith("invalid-image")], [])

    def test_attached_raster_with_wrong_magic_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fake = Path(td) / "chart.png"
            fake.write_bytes(b"GIF89a" + b"\x00" * 64)
            with self.assertRaises(steer_cli.SteerError) as ctx:
                steer_cli.prepare_attachment(fake)
            self.assertIn("failed PNG magic header check", str(ctx.exception))
            ok = Path(td) / "ok.png"
            ok.write_bytes(_png())
            self.assertEqual(steer_cli.prepare_attachment(ok)["mime"], "image/png")

    def test_missing_linear_project_link_warns_in_cli_but_never_blocks(self) -> None:
        card = self._card(
            body="M2 milestone slipped; the two issues below are blocked.",
            links=[{"label": "ENG-1", "url": "https://linear.app/example/issue/ENG-1", "kind": "issue"}],
        )
        errors, warnings = steer_cli.validate_card_payload(card)
        self.assertEqual(errors, [])
        self.assertTrue(any(w.startswith("missing-project-link: ") for w in warnings), warnings)
        # The gate still bounces it (after enrichment), from the same rule.
        self.assertTrue(steer_validate.missing_linear_project_link(card["subject"], card["body"], "", card["links"]))
        with_project = card["links"] + [{"label": "Proj", "url": "https://linear.app/example/project/proj", "kind": "project"}]
        _, warnings = steer_cli.validate_card_payload(self._card(body=card["body"], links=with_project))
        self.assertFalse(any(w.startswith("missing-project-link") for w in warnings))

    def test_a_card_about_a_doc_must_link_the_doc_itself(self) -> None:
        project = {"label": "Q2 Launch", "url": "https://linear.app/example/project/q2-launch-001122334455", "kind": "project"}
        pr = {"label": "Doc PR #42", "url": "https://github.com/example/app/pull/42", "kind": "pr"}
        card = {
            "kind": "question",
            "subject": "Launch brief v2: 15 notes ready — share full Doc or outline first?",
            "body": "Review these notes and pick whether the reviewer sees the full Doc in one pass.",
            "context": "## Notes\n- One\n- Two",
            "options": [{"key": "A", "label": "Full Doc"}, {"key": "B", "label": "Outline first"}],
            "links": [project, pr],
        }
        opts, _ = steer_validate.parse_card_options(card["options"])
        # The flagged shape: a project and a pull request (even one labelled "Doc"), but not the document.
        self.assertEqual(steer_validate.preflight_card_problem(card, card["subject"], opts, False), "missing-doc-link")
        errors, _ = steer_cli.validate_card_payload(dict(card))
        self.assertTrue(any(e.startswith("missing-doc-link: ") for e in errors), errors)
        for url, label in (
            ("https://linear.app/example/document/launch-brief-review-aabbccddeeff", "Launch brief review"),
            ("https://github.com/example/app/blob/main/notes/launch-brief.md", "Write-up"),
            ("https://docs.google.com/document/d/abc/edit", "Brief"),
            ("https://example.com/share/abc", "Launch Doc"),
        ):
            with self.subTest(url=url):
                linked = dict(card, links=[project, {"label": label, "url": url, "kind": "link"}])
                self.assertIsNone(steer_validate.preflight_card_problem(linked, card["subject"], opts, False))
        for url in ("https://linear.app/example/issue/ENG-1", "https://github.com/example/app/blob/main/app.py",
                    "https://linear.app/example/project/doc-review"):
            with self.subTest(not_a_doc=url):
                linked = dict(card, links=[{"label": "Launch Doc", "url": url, "kind": "link"}])
                self.assertEqual(steer_validate.preflight_card_problem(linked, card["subject"], opts, False), "missing-doc-link")
        # Lower-case phrasing that names a document counts; documentation, Docker and the context alone do not.
        for subject, body, flagged in (
            ("Pricing copy ready", "Read the doc before you pick.", True),
            ("Pricing copy ready", "The Linear doc has both drafts.", True),
            ("Runbook synced", "Docs updated and Docker images rebuilt.", False),
            ("Deploy finished", "We will document the change tomorrow.", False),
            ("Guard shipped", "Roll out the doc-link guard to all accounts.", False),
        ):
            with self.subTest(body=body):
                plain = {"kind": "notice", "subject": subject, "body": body, "links": []}
                self.assertEqual(steer_validate.preflight_card_problem(plain, subject, [], False),
                                 "missing-doc-link" if flagged else None)
        dump = {"kind": "dump", "subject": "Thought", "body": "Put the notes in the Doc", "links": []}
        self.assertIsNone(steer_validate.preflight_card_problem(dump, dump["subject"], [], False))

    def test_topic_tip_only_on_root_cards(self) -> None:
        tip = "tip: pass --topic <slug> so living updates fold cleanly into one card"
        root = {"kind": "notice", "subject": "Deploy finished", "body": "All checks are green."}
        self.assertIn(tip, steer_cli.validate_card_payload(dict(root))[1])
        self.assertNotIn(tip, steer_cli.validate_card_payload({**root, "parent_code": "AB12"})[1])
        self.assertNotIn(tip, steer_cli.validate_card_payload({**root, "closes_codes": ["AB12"]})[1])

    def test_action_meta_uses_the_daemon_validator(self) -> None:
        card = {"kind": "action", "subject": "Rotate key", "body": "Rotate the staging key.", "topic_key": "ops:key",
                "action_meta": {"hint": "x" * 41}}
        errors, _ = steer_cli.validate_card_payload(card)
        self.assertIn("invalid-action-meta: action_meta.hint exceeds 40 chars", errors)
        with self.assertRaises(ValueError):
            desk_d.validate_action_meta(card["action_meta"])

    def test_action_as_notice_bounces_human_checklists_and_allows_legit_notices(self) -> None:
        checklist_notice = self._card(
            subject="Next for password vault: create service account",
            body=(
                "To finish setup:\n"
                "1. Check admin settings to confirm account ownership.\n"
                "2. Create the service account scoped to the vault.\n"
                "3. Wire that token with the platform team."
            ),
        )
        self.assertEqual(
            steer_validate.preflight_card_problem(checklist_notice, checklist_notice["subject"], [], False),
            "action-as-notice",
        )
        errors, _ = steer_cli.validate_card_payload(checklist_notice)
        self.assertTrue(any(e.startswith("action-as-notice: ") for e in errors), errors)

        step_label_notice = self._card(
            subject="Dashboard setup steps",
            body="Step 1: Open billing settings.\nStep 2: Rotate the webhook secret.",
        )
        self.assertEqual(
            steer_validate.preflight_card_problem(step_label_notice, step_label_notice["subject"], [], False),
            "action-as-notice",
        )

        handoff_notice = self._card(
            subject="Paste this into a fresh agent on your laptop",
            body="Copy the prompt below into a fresh agent session to run the read-only walkthrough.",
            context="## Prompt\n```copy\nRun the walkthrough.\n```",
        )
        self.assertEqual(
            steer_validate.preflight_card_problem(handoff_notice, handoff_notice["subject"], [], False),
            "action-as-notice",
        )

        # Same checklist sent cleanly as kind='action' passes pre-flight.
        action_card = {
            "kind": "action",
            "subject": "Create service account for vault",
            "body": "Admin access is ready. Create the scoped service account.",
            "topic_key": "ops:vault-setup",
            "action_meta": {
                "unblocks": "Lets agents read vault secrets",
                "hint": "~2 min",
                "steps": [
                    "Check admin settings to confirm account ownership.",
                    "Create the service account scoped to the vault.",
                ],
            },
        }
        self.assertIsNone(steer_validate.preflight_card_problem(action_card, action_card["subject"], [], False))
        self.assertEqual(steer_cli.validate_card_payload(action_card)[0], [])

        # Legitimate notices with diagnostic numbered findings or past-tense recaps still pass cleanly.
        diagnostic_notice = self._card(
            subject="Live check: text survives reload; 2 UX traps found",
            body=(
                "Tested live right now:\n"
                "1. Reload lands back on the list view instead of the editor.\n"
                "2. Photo-only drafts are not kept after refresh."
            ),
        )
        self.assertIsNone(steer_validate.preflight_card_problem(diagnostic_notice, diagnostic_notice["subject"], [], False))
        self.assertEqual(steer_cli.validate_card_payload(diagnostic_notice)[0], [])

        plan_in_ctx_notice = self._card(
            subject="Merged PR #120 and 2-step rollout plan",
            body="PR #120 is merged cleanly.",
            context="## Rollout\n1. Enable flag on staging.\n2. Promote to production tomorrow.",
        )
        self.assertIsNone(steer_validate.preflight_card_problem(plan_in_ctx_notice, plan_in_ctx_notice["subject"], [], False))
        self.assertEqual(steer_cli.validate_card_payload(plan_in_ctx_notice)[0], [])


class CliOutputTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.snap_base = Path(self.tmp.name) / "snaps"
        self.snap_base.mkdir(mode=0o755)

    def _run(self, argv, *, user=None, runner=None):
        out_buf, err_buf = io.StringIO(), io.StringIO()
        kwargs = {"override_user": user or steer_cli.OPERATOR_USERNAME, "snapshot_base_dir": self.snap_base}
        if runner is not None:
            kwargs["runner"] = runner
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            rc = steer_cli.main(argv, **kwargs)
        return rc, out_buf.getvalue(), err_buf.getvalue()

    BASE = ["notice", "--subject", "Deploy finished", "--body", "All checks are green."]

    def test_bare_run_prints_not_sent_as_first_stderr_line_and_exits_zero(self) -> None:
        rc, out, err = self._run(self.BASE)
        self.assertEqual(rc, 0)
        first = err.splitlines()[0]
        self.assertTrue(first.startswith("NOT SENT — add --send"), err)
        self.assertIn("--dry-run", first)
        self.assertIn('"subject": "Deploy finished"', out)

    def test_explicit_dry_run_and_out_do_not_print_not_sent(self) -> None:
        rc, _, err = self._run(self.BASE + ["--dry-run"])
        self.assertEqual(rc, 0)
        self.assertNotIn("NOT SENT", err)
        self.assertIn("dry-run only", err)
        rc, _, err = self._run(self.BASE + ["--out", str(Path(self.tmp.name) / "card.json")])
        self.assertEqual(rc, 0)
        self.assertNotIn("NOT SENT", err)

    def test_context_over_4000_fails_closed_and_over_1600_tips_on_stderr(self) -> None:
        ctx_file = Path(self.tmp.name) / "ctx.md"
        ctx_file.write_text(_short_line_context(4100), encoding="utf-8")
        rc, _, err = self._run(self.BASE + ["--context-file", str(ctx_file), "--dry-run"])
        self.assertNotEqual(rc, 0)
        self.assertIn("context-too-long", err)
        ctx_file.write_text(_short_line_context(1700), encoding="utf-8")
        rc, _, err = self._run(self.BASE + ["--context-file", str(ctx_file), "--dry-run"])
        self.assertEqual(rc, 0, err)
        self.assertIn("steer warning: tip: context is ", err)

    def test_topic_tip_suppressed_with_parent_or_closes(self) -> None:
        tip = "tip: pass --topic"
        self.assertIn(tip, self._run(self.BASE + ["--dry-run"])[2])
        self.assertNotIn(tip, self._run(self.BASE + ["--parent", "AB12", "--dry-run"])[2])
        self.assertNotIn(tip, self._run(self.BASE + ["--closes", "AB12", "--dry-run"])[2])

    def test_gate_send_says_it_was_queued_at_the_gate(self) -> None:
        biz_user = sorted(steer_cli.ALLOWLISTED_BUSINESSES)[0] + "-agent"
        seen = []

        def gate(argv, **_kw):
            seen.append(argv)
            return subprocess.CompletedProcess(argv, 0, stdout="queued", stderr="")

        rc, out, err = self._run(self.BASE + ["--topic", "ops:deploy", "--send"], user=biz_user, runner=gate)
        self.assertEqual(rc, 0, err)
        self.assertEqual(len(seen), 1)
        self.assertEqual(out.strip(), "OK queued (gate)")
        self.assertNotIn("NOT SENT", err)


if __name__ == "__main__":
    unittest.main()
