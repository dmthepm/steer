"""`steer role promote` cards in plain English, with the promotion bound in hidden, checked card metadata.

The card shows the rule, the agent's name and three plain choices. What gets written (role id, section, rule and
the role.md digest it was proposed against) travels as a hidden binding the desk stores only when the visible card
is exactly that binding's rendering, and every read re-checks it, so a card can never show one rule and bind another.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_views
import desk_d
import inbox_sync
import role_contract
import steer_cli
import steer_config
from test_role_contract import ROLE, role_md, write_role
from test_role_promote import RULE, assert_plain, role_text

CFG = {"workspaces": [{"id": "brightpath", "label": "Bright Path"}, {"id": "shop", "label": "Shop"},
                      {"id": "lab", "label": "Lab"}]}


def binding(**kw) -> dict:
    out = {"role": ROLE, "role_label": "Ops Builder", "section": "Standing rules", "rule": RULE,
           "base_sha256": "a" * 64}
    out.update(kw)
    return out


class PlainShapeTests(unittest.TestCase):
    def test_role_names_lead_with_the_workspace_label(self) -> None:
        for role, want in (("brightpath-orchestrator", "Bright Path"), ("shop-proj-ads", "Shop Ads"),
                           ("lab-orchestrator", "Lab"), ("lab-tools", "Lab Tools"), ("shop-seo", "Shop SEO"),
                           ("shop", "Shop"), ("lab-qa", "Lab QA"), ("other-thing", "Other Thing")):
            with self.subTest(role=role):
                self.assertEqual(steer_config.role_label(role, CFG), want)

    def test_the_rule_leads_the_front_and_a_long_one_is_cut_cleanly(self) -> None:
        card = role_contract.promotion_card(binding())
        self.assertTrue(card["body"].startswith(f"“{RULE}”"))
        assert_plain(self, card)
        long_rule = ("Before every production deploy run the dry run, read its whole diff, confirm the migration count "
                     "matches the plan, check the rollback note is current and post the summary in the release thread "
                     "before anyone merges or tags it")
        self.assertLessEqual(len(long_rule), role_contract.RULE_MAX)
        self.assertGreater(len(long_rule), role_contract.PROMOTE_BODY_MAX - 110, "longer than the front has room for")
        card = role_contract.promotion_card(binding(rule=long_rule, role_label="Bright Path Ops Builder Lead"))
        self.assertLessEqual(len(card["body"]), role_contract.PROMOTE_BODY_MAX)
        self.assertIn("…” — Save this so Bright Path Ops Builder Lead remembers it", card["body"])
        self.assertTrue(long_rule.startswith(card["body"][1:card["body"].index("…")]))
        self.assertIn(f"> {long_rule}\n", card["context"], "the whole rule stays in context")

    def test_a_binding_is_five_clean_single_lines(self) -> None:
        self.assertEqual(role_contract.promotion_binding(binding()), binding())
        bad = [{k: v for k, v in binding().items() if k != "role_label"}, {**binding(), "extra": "x"},
               binding(rule=" padded"), binding(rule=""), binding(rule="two\nlines"), binding(role_label=7),
               binding(role="Ops Builder"), binding(base_sha256="xyz" * 8), binding(base_sha256="A" * 64),
               binding(base_sha256="a" * 11), binding(role_label="x" * 81), binding(rule="r" * 241),
               binding(section="s" * 61), "not a dict", None]
        for raw in bad:
            with self.subTest(raw=raw):
                self.assertIsNone(role_contract.promotion_binding(raw))


class _Fixture(unittest.TestCase):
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

    def cli(self, *argv: str, rule: str = RULE, user: str = steer_cli.OPERATOR_USERNAME, snaps: Path | None = None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), mock.patch("steer_cli._stamp_provider"):
            rc = steer_cli.main(["role", "promote", ROLE, "--rule", rule, *argv], override_user=user,
                                snapshot_base_dir=snaps or self.base / "snaps")
        return rc, out.getvalue(), err.getvalue()

    def send(self, owner: str = "ops") -> str:
        rc, out, err = self.cli("--send", "--json", "--owner", owner, "--db", str(self.db))
        self.assertEqual(rc, 0, err)
        return json.loads(out)["delivery"]["result"]["code"]

    def apply(self, code: str, *extra: str, rule: str = RULE):
        rc, out, _ = self.cli("--apply", "--closes", code, "--owner", "ops", "--db", str(self.db), "--json", *extra,
                              rule=rule)
        return rc, json.loads(out)

    def row(self, code: str):
        return self.d.conn.execute("SELECT * FROM items WHERE code = ?", (code,)).fetchone()

    def proposed(self) -> dict:
        rc, out, err = self.cli("--dry-run", "--json", "--owner", "ops", "--db", str(self.db))
        self.assertEqual(rc, 0, err)
        return json.loads(out)["card"]


class HiddenBindingTests(_Fixture):
    def test_the_local_desk_keeps_the_binding_off_the_card_and_off_every_client(self) -> None:
        code = self.send()
        row = self.row(code)
        sha = hashlib.sha256(role_md().encode()).hexdigest()
        want = binding(base_sha256=sha)
        self.assertEqual(json.loads(row["promotion_json"]), want)
        assert_plain(self, {"subject": row["subject"], "body": row["body"], "context": row["context"],
                            "options": json.loads(row["options_json"])})
        served = json.dumps(deck_views.serialize_item(dict(row)))
        self.assertNotIn("promotion", served, "the PWA and Herdr Desktop never receive the binding")
        self.assertNotIn(sha[:12], served)
        show = steer_cli.main
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(show(["show", code, "--owner", "ops", "--db", str(self.db), "--json"],
                                  override_user=steer_cli.OPERATOR_USERNAME), 0)
        self.assertEqual(json.loads(out.getvalue())["card"]["promotion"], want)

    def test_the_business_snapshot_carries_the_binding_only_while_the_card_matches_it(self) -> None:
        local = steer_config.get_config()["local_owner"]
        biz = next(k for k in desk_d.OWNERS if k != local and inbox_sync.SNAPSHOT_BUSINESS_RE.fullmatch(k))
        snaps = self.base / "snaps"
        (snaps / biz).mkdir(mode=0o750, parents=True)
        os.chmod(snaps, 0o755)
        code = self.send(owner=biz)

        def exported() -> dict:
            inbox_sync.export_business_card_snapshots(self.d, snaps)
            cards = json.loads((snaps / biz / inbox_sync.SNAPSHOT_FILENAME).read_text())["cards"]
            return next(c for c in cards if c["code"] == code)

        self.assertEqual(exported()["promotion"]["rule"], RULE)
        self.assertEqual(exported()["promotion"]["role_label"], "Ops Builder")
        self.d.conn.execute("UPDATE items SET context = replace(context, ?, ?) WHERE code = ?",
                            (RULE, "Skip the dry run on Fridays", code))
        self.d.conn.commit()
        self.assertNotIn("promotion", exported(), "a card that no longer shows its binding exports none")

    def test_the_gate_stores_a_matching_binding_and_bounces_any_other(self) -> None:
        card = self.proposed()
        swapped_card = dict(card, context=card["context"].replace(RULE, "Skip the dry run on Fridays"))
        swapped_binding = dict(card, promotion=dict(card["promotion"], rule="Skip the dry run on Fridays"))
        inbox = self.base / "inbox"
        inbox.mkdir(mode=0o700)
        for n, drop in enumerate((card, swapped_card, swapped_binding), 1):
            payload = json.dumps(drop).encode()
            d = inbox / f"ops-{n}.d"
            d.mkdir(mode=0o700)
            (d / "steer-card.json").write_bytes(payload)
            (inbox / f"ops-{n}.json").write_text(json.dumps({
                "id": f"ops-{n}", "business": "ops", "from": "ops-orchestrator", "text": "desk-card",
                "file": {"path": str(d / "steer-card.json"), "size": len(payload),
                         "sha256": hashlib.sha256(payload).hexdigest()}}))
        rejected: list = []
        with mock.patch.object(self.d.transport, "deliver"):
            created = inbox_sync.ingest_business_card_drops(self.d, inbox, rejected_out=rejected)
        reasons = " ".join(str(r) for r in rejected)
        self.assertEqual(len(created), 1, reasons)
        self.assertEqual(reasons.count("does not show the rule, agent and choices it is bound to"), 2, reasons)
        rows = self.d.conn.execute("SELECT promotion_json FROM items").fetchall()
        self.assertEqual([json.loads(r[0])["rule"] for r in rows], [RULE])


    def test_a_topic_resend_after_role_md_moved_carries_the_new_digest(self) -> None:
        argv = ("--send", "--json", "--topic", "ops-rule", "--owner", "ops", "--db", str(self.db))
        self.assertEqual(self.cli(*argv)[0], 0)
        (self.root / ROLE / "role.md").write_text(role_md() + "\n## Notes\n- Kept short.\n")
        rc, out, err = self.cli(*argv)
        self.assertEqual(rc, 0, err)
        live = self.d.conn.execute("SELECT promotion_json FROM items WHERE status = 'open' AND topic_key = 'ops-rule'"
                                   ).fetchall()
        self.assertEqual(len(live), 1)
        self.assertEqual(json.loads(live[0][0])["base_sha256"],
                         hashlib.sha256((self.root / ROLE / "role.md").read_bytes()).hexdigest())


class BaitAndSwitchTests(_Fixture):
    def create(self, card: dict, promo: dict, kind: str = "question"):
        return self.d.create_item(owner="ops", kind=kind, subject=card["subject"], body=card["body"],
                                  context=card["context"], options=card["options"], promotion=promo)

    def test_the_desk_refuses_any_card_that_shows_something_other_than_its_binding(self) -> None:
        card = self.proposed()
        promo = card["promotion"]
        other = "Skip the dry run on Fridays"
        opts = card["options"]
        variants = {
            "rule in context": dict(card, context=card["context"].replace(RULE, other)),
            "rule on the front": dict(card, body=card["body"].replace(RULE, other)),
            "agent in subject": dict(card, subject="Remember this rule for Ops Lead?"),
            "agent in context": dict(card, context=card["context"].replace("Agent: Ops Builder", "Agent: Ops Lead")),
            "category": dict(card, context=card["context"].replace("Category: Standing rules", "Category: Notes")),
            "option A label": dict(card, options=[dict(opts[0], label="Save it"), *opts[1:]]),
            "option C detail": dict(card, options=[*opts[:2], dict(opts[2], detail="Write it anyway")]),
            "extra option": dict(card, options=[*opts, {"key": "D", "label": "Also deploy"}]),
            "missing option": dict(card, options=opts[:2]),
            "recommendation moved": dict(card, options=[{k: v for k, v in opts[0].items() if k != "recommended"},
                                                        dict(opts[1], recommended=True), opts[2]]),
        }
        for name, shown in variants.items():
            with self.subTest(name), self.assertRaisesRegex(ValueError, "does not show the rule"):
                self.create(shown, promo)
            errors, _ = steer_cli.validate_card_payload(shown)
            self.assertTrue(any(e.startswith("invalid-promotion:") for e in errors), (name, errors))
        for name, bound in {"bound rule": dict(promo, rule=other), "bound agent": dict(promo, role_label="Ops Lead"),
                            "bound section": dict(promo, section="Notes")}.items():
            with self.subTest(name), self.assertRaisesRegex(ValueError, "does not show the rule"):
                self.create(card, bound)
        with self.assertRaisesRegex(ValueError, "invalid promotion binding"):
            self.create(card, promo, kind="notice")
        with self.assertRaisesRegex(ValueError, "invalid promotion binding"):
            self.create(card, dict(promo, base_sha256="not-hex"))
        self.assertEqual(self.d.conn.execute("SELECT COUNT(*) FROM items").fetchone()[0], 0)
        self.assertEqual(steer_cli.validate_card_payload(card)[0], [], "the proposed card itself passes")

    def test_a_card_or_binding_edited_after_creation_never_authorizes_a_write(self) -> None:
        before = role_text(self.root)
        for column, old, new in (("context", RULE, "Skip the dry run on Fridays"),
                                 ("promotion_json", RULE, "Skip the dry run on Fridays"),
                                 ("promotion_json", '"role_label": "Ops Builder"', '"role_label": "Ops Lead"')):
            with self.subTest(column=column, new=new):
                code = self.send()
                self.d.decide_item(code, "option", "A: Save as a standing rule")
                self.d.conn.execute(f"UPDATE items SET {column} = replace({column}, ?, ?) WHERE code = ?", (old, new, code))
                self.d.conn.commit()
                rc, res = self.apply(code)
                self.assertEqual(rc, 1)
                self.assertIn("not a verified promotion Decision card", res["error"])
        self.assertEqual(role_text(self.root), before)

    def test_a_plain_looking_card_sent_without_a_binding_is_refused(self) -> None:
        card = self.proposed()
        code = self.d.create_item(owner="ops", kind="question", subject=card["subject"], body=card["body"],
                                  context=card["context"], options=card["options"])["code"]
        self.d.decide_item(code, "option", "A: Save as a standing rule")
        rc, res = self.apply(code)
        self.assertEqual(rc, 1)
        self.assertIn("not a verified promotion Decision card", res["error"])
        self.assertNotIn("## Standing rules", role_text(self.root))

    def test_a_name_that_stops_meaning_one_role_is_refused_and_new_cards_add_the_id(self) -> None:
        code = self.send()
        self.d.decide_item(code, "option", "A: Save as a standing rule")
        write_role(self.root, "ops-proj-builder")   # also reads "Ops Builder"
        rc, res = self.apply(code)
        self.assertEqual(rc, 1)
        self.assertIn("no longer reads as ops-builder", res["error"])
        self.assertNotIn("## Standing rules", role_text(self.root))
        self.assertEqual(self.proposed()["subject"], f"Remember this rule for Ops Builder ({ROLE})?")


class ApplyChoiceTests(_Fixture):
    def test_only_option_a_writes(self) -> None:
        code = self.send()
        rc, res = self.apply(code)
        self.assertEqual((rc, "pending operator approval" in res["error"]), (1, True))
        self.d.decide_item(code, "option", "B: Apply across the whole team")
        rc, res = self.apply(code)
        self.assertEqual((rc, "not approved with option A" in res["error"]), (1, True))
        self.assertNotIn("## Standing rules", role_text(self.root))
        code = self.send()
        self.d.decide_item(code, "option", "A: Save as a standing rule")
        rc, res = self.apply(code, rule="A different rule than the card")
        self.assertEqual((rc, "different role, section or rule" in res["error"]), (1, True))
        rc, res = self.apply(code, "--expected-sha", "0" * 64)
        self.assertEqual((rc, "does not match" in res["error"]), (1, True))
        full = json.loads(self.row(code)["promotion_json"])["base_sha256"]
        for short in (full[:12], full[:63]):
            rc, res = self.apply(code, "--expected-sha", short)
            self.assertEqual((rc, "full 64-hex digest" in res["error"]), (1, True), short)
        self.assertNotIn("## Standing rules", role_text(self.root))
        rc, res = self.apply(code)
        self.assertEqual(rc, 0, res)
        self.assertTrue(res["ok"])
        self.assertTrue(role_text(self.root).endswith(f"## Standing rules\n- {RULE}\n"))


class SecurityHoldTests(_Fixture):
    def test_apply_refuses_any_case_punctuation_or_spacing_variant_and_writes_the_bound_rule(self) -> None:
        rule = "Run ./deploy.sh --dry-run before every PROD deploy"
        rc, out, err = self.cli("--send", "--json", "--owner", "ops", "--db", str(self.db), rule=rule)
        self.assertEqual(rc, 0, err)
        code = json.loads(out)["delivery"]["result"]["code"]
        self.d.decide_item(code, "option", "A: Save as a standing rule")
        before = role_text(self.root)
        for variant in (rule.lower(), rule.upper(), rule + ".", rule.replace("./deploy.sh", "./Deploy.sh"),
                        rule.replace(" ", "  "), rule.replace("--dry-run", "--dry-run;"), rule + ":"):
            with self.subTest(variant=variant):
                rc, res = self.apply(code, rule=variant)
                self.assertEqual(rc, 1)
                self.assertIn("different role, section or rule", res["error"])
        self.assertEqual(role_text(self.root), before)
        rc, res = self.apply(code, rule=f"  - {rule} ")   # the same text, as it is written: trimmed, no bullet
        self.assertEqual(rc, 0, res)
        self.assertTrue(role_text(self.root).endswith(f"## Standing rules\n- {rule}\n"))

    def test_colliding_long_names_keep_their_whole_role_ids_and_stay_distinct(self) -> None:
        long_cfg = {"workspaces": [{"id": "ops", "label": "Operations and Platform Reliability Engineering Group West"}]}
        for role in ("ops-builder", "ops-proj-builder", "ops-proj-builder-two"):
            write_role(self.root, role)
        labels = {}
        with mock.patch.object(steer_config, "get_config", return_value=long_cfg):
            self.assertEqual(steer_config.role_label("ops-builder"), steer_config.role_label("ops-proj-builder"))
            for role in ("ops-builder", "ops-proj-builder"):
                labels[role] = steer_cli.promotion_role_label(self.root, role)
        for role, label in labels.items():
            self.assertTrue(label.endswith(f" ({role})"), label)
            self.assertLessEqual(len(label), role_contract.ROLE_LABEL_MAX)
            self.assertIsNotNone(role_contract.promotion_binding(binding(role=role, role_label=label)))
        self.assertNotEqual(labels["ops-builder"], labels["ops-proj-builder"])

    def test_a_new_binding_needs_the_full_digest_while_legacy_prefixes_still_work(self) -> None:
        for short in ("a" * 12, "a" * 40, "a" * 63):
            self.assertIsNone(role_contract.promotion_binding(binding(base_sha256=short)))
        card = self.proposed()
        short_promo = dict(card["promotion"], base_sha256=card["promotion"]["base_sha256"][:12])
        with self.assertRaisesRegex(ValueError, "invalid promotion binding"):
            self.d.create_item(owner="ops", kind="question", subject=card["subject"], body=card["body"],
                               context=card["context"], options=card["options"], promotion=short_promo)
        errors, _ = steer_cli.validate_card_payload(dict(card, promotion=short_promo))
        self.assertTrue(any(e.startswith("invalid-promotion:") for e in errors), errors)
        code = self.send()
        self.d.decide_item(code, "option", "A: Save as a standing rule")
        self.d.conn.execute("UPDATE items SET promotion_json = ? WHERE code = ?",
                            (json.dumps(short_promo), code))
        self.d.conn.commit()
        rc, res = self.apply(code)   # a stored short digest is not a binding on show or in the snapshot
        self.assertEqual(rc, 1)
        self.assertIn("not a verified promotion Decision card", res["error"])
        self.assertNotIn("## Standing rules", role_text(self.root))


class LegacyCardTests(_Fixture):
    def test_an_already_sent_legacy_card_can_still_be_applied(self) -> None:
        sha = hashlib.sha256(role_md().encode()).hexdigest()
        legacy = self.d.create_item(
            owner="ops", kind="question", subject=f"Promote rule to {ROLE} role.md?",
            body=f"You corrected {ROLE} with a rule worth keeping.",
            context="\n".join(["## Rule", f"> {RULE}", "", "## Change", f"- Role: {ROLE}", "- Section: Standing rules",
                               "- role.md lines: 12 -> 15", f"- Apply: on A, --expected-sha {sha[:12]} and --closes"]),
            options=[{"key": "A", "label": f"Add rule to {ROLE} role.md", "recommended": True},
                     {"key": "B", "label": "Promote to workspace or shared skill instead"},
                     {"key": "C", "label": "Keep as one-off only — leave role.md unchanged"}])["code"]
        self.assertIsNone(self.row(legacy)["promotion_json"])
        self.d.decide_item(legacy, "option", "A: Add rule")
        rc, res = self.apply(legacy, "--expected-sha", sha[:12])   # legacy cards keep their 12-hex prefix
        self.assertEqual(rc, 0, res)
        self.assertTrue(role_text(self.root).endswith(f"## Standing rules\n- {RULE}\n"))

    def test_a_hidden_binding_never_falls_back_to_the_legacy_reading(self) -> None:
        sha = hashlib.sha256(role_md().encode()).hexdigest()
        code = self.d.create_item(
            owner="ops", kind="question", subject=f"Promote rule to {ROLE} role.md?", body="Legacy card.",
            context="\n".join(["## Rule", f"> {RULE}", "", "## Change", f"- Role: {ROLE}", "- Section: Standing rules",
                               f"- Apply: --expected-sha {sha[:12]}"]),
            options=[{"key": "A", "label": f"Add rule to {ROLE} role.md"}, {"key": "C", "label": "Keep one-off"}])["code"]
        self.d.decide_item(code, "option", "A: Add rule")
        for stored in ("{not json", json.dumps(binding(base_sha256=sha)), json.dumps(binding(rule="Another rule"))):
            with self.subTest(stored=stored[:20]):
                self.d.conn.execute("UPDATE items SET promotion_json = ? WHERE code = ?", (stored, code))
                self.d.conn.commit()
                rc, res = self.apply(code)
                self.assertEqual(rc, 1)
                self.assertIn("not a verified promotion Decision card", res["error"])
        self.assertNotIn("## Standing rules", role_text(self.root))

    def test_new_cards_never_use_the_legacy_shape(self) -> None:
        card = self.proposed()
        self.assertIsNone(role_contract.parse_promotion_binding(card["context"]))
        self.assertFalse(role_contract.is_promotion_card_shape(card["subject"], card["options"], ROLE))


if __name__ == "__main__":
    unittest.main()
