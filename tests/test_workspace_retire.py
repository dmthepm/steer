#!/usr/bin/env python3
"""`steer workspace retire|restore` (HS613): a dry run that names what a workspace still holds, an apply that refuses
while a reply is owed and keeps the prior config, a restore that round-trips it, and a retired workspace that stops
raising its own alerts while its cards stay readable and inert."""

from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import unittest
from contextlib import ExitStack, closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_views  # noqa: E402
import desk_d  # noqa: E402
import steer_cli  # noqa: E402
import steer_guards  # noqa: E402
import system_status  # noqa: E402
import workspace_retire  # noqa: E402

AB = [{"key": "A", "label": "Ship"}, {"key": "B", "label": "Hold"}]
# Hand-written, not json.dumps output: a restore must give these exact bytes back.
CONFIG_TEXT = """{
  "schema": "steer-config.v1", "local_owner": "ops",
  "workspaces": [
    {"id": "ops", "label": "Ops", "letter": "O", "orchestrator": "ops-orchestrator"},
    {"id": "personal", "label": "Personal", "letter": "L", "orchestrator": "personal-orchestrator", "pulse": true},
    {"id": "product", "label": "Product", "letter": "P"}
  ],
  "runtime": {"single_user": true, "routines": [{"owner": "personal", "snapshot": "/srv/p/routines.json"}]}
}
"""


class _Transport:
    single_user = False

    def deliver(self, owner, target_agent, prompt_text, **_kw):
        return "delivered", "ok"


def run_cli(argv, **kw):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            rc = steer_cli.main(argv, override_user=steer_cli.OPERATOR_USERNAME, **kw)
        except SystemExit as exc:
            rc = int(exc.code) if isinstance(exc.code, int) else 2
    return rc, out.getvalue(), err.getvalue()


class RetireFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)
        self.cfg = self.state / "steer.config.json"
        self.cfg.write_text(CONFIG_TEXT, encoding="utf-8")
        os.chmod(self.cfg, 0o600)
        self.db_path = self.state / "desk.db"
        self.playbooks = self.state / "playbooks.toml"
        env = {"STEER_STATE_DIR": str(self.state), "STEER_PLAYBOOKS_PATH": str(self.playbooks)}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("STEER_CONFIG", None)
        self.assertIn("personal", desk_d.OWNERS)
        self.d = desk_d.DeskDaemon(self.db_path, transport=_Transport())
        self.addCleanup(self.d.close)
        with self.d.conn:
            self.d.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                                (desk_d.OWED_SINCE_META_KEY,
                                 desk_d.iso_utc(dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1))))

    def ask(self, owner="personal", subject="Ship it?"):
        return self.d.create_item(owner=owner, kind="question", subject=subject, body="Ready.", options=AB)["code"]

    def alert(self, owner, key, subject):
        return self.d.upsert_alert_item(owner=owner, alert_key=key, subject=subject, body="Still down.",
                                        alert_meta={"alert_key": key, "severity": "urgent"})["code"]

    def severity(self, code):
        row = self.d.conn.execute("SELECT alert_meta_json FROM items WHERE code = ?", (code,)).fetchone()
        return json.loads(row[0])["severity"]

    def alert_severity(self, owner, key):
        row = self.d.conn.execute("SELECT alert_meta_json FROM items WHERE owner = ? AND alert_key = ?",
                                  (owner, key)).fetchone()
        return json.loads(row[0])["severity"]

    def fence_count(self):
        return self.d.conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type = 'trigger' "
                                   "AND name LIKE 'steer_retire_fence_%'").fetchone()[0]

    def cli(self, *argv):
        return run_cli(["workspace", *argv])


class DryRunTests(RetireFixture):
    def test_dry_run_names_what_the_workspace_holds_and_changes_nothing(self) -> None:
        open_code = self.ask(subject="Pick a vendor")
        answered = self.ask(subject="Ship the patch?")
        self.d.decide_item(answered, "option", "A: Ship")  # queued to personal-orchestrator, not yet sent
        alert = self.alert("personal", "uptime:site", "Site down")
        guard = self.alert("ops", "agent:personal-orchestrator:blocked", "Agent needs attention")
        other_guard = self.alert("ops", "agent:ops-orchestrator:blocked", "Agent needs attention")
        # Playbook custody refuses a world-writable ancestor such as /tmp, so this file lives under home.
        pb_dir = tempfile.TemporaryDirectory(prefix="steer-retire-test-", dir=Path.home())
        self.addCleanup(pb_dir.cleanup)
        os.chmod(pb_dir.name, 0o700)
        self.playbooks = Path(pb_dir.name) / "playbooks.toml"
        os.environ["STEER_PLAYBOOKS_PATH"] = str(self.playbooks)
        self.playbooks.write_text('[playbooks.digest]\ntitle = "Digest"\nschedule = "0 9 * * *"\n'
                                  'skill = "catch-up"\nworkspace = "personal"\n', encoding="utf-8")
        os.chmod(self.playbooks, 0o600)
        before = self.cfg.read_bytes()

        rc, out, _err = self.cli("retire", "personal", "--json")
        res = json.loads(out)
        self.assertEqual(rc, 1, "a dry run with blockers exits 1")
        self.assertTrue(res["dry_run"])
        self.assertEqual([c["code"] for c in res["open_cards"]], [open_code])
        self.assertEqual(sorted(a["code"] for a in res["open_alerts"]), sorted([alert, guard]))
        self.assertNotIn(other_guard, [a["code"] for a in res["open_alerts"]])
        self.assertEqual([p["code"] for p in res["pending_deliveries"]], [answered])
        self.assertEqual(res["playbooks"], ["digest"])
        self.assertEqual(res["config_change"], {"remove_workspace": "personal", "remove_routines": 1,
                                                "remaining": ["ops", "product"]})
        self.assertEqual({b["what"] for b in res["blockers"]}, {"owed", "deliveries", "playbooks"})
        self.assertTrue(any("personal-orchestrator" in s and "offline" in s for s in res["stops"]))
        self.assertEqual(res["undo"], "steer workspace restore personal")
        self.assertEqual(self.cfg.read_bytes(), before)
        self.assertFalse((self.state / "retired-workspaces").exists())

        rc, out, _err = self.cli("retire", "personal")
        self.assertIn("dry run, nothing changed", out)
        self.assertIn("Cannot apply yet", out)
        self.assertIn("Restart Steer", out)

    def test_primary_and_unknown_workspaces_are_refused(self) -> None:
        rc, out, _err = self.cli("retire", "ops", "--json")
        self.assertEqual(rc, 1)
        self.assertIn("primary", {b["what"] for b in json.loads(out)["blockers"]})
        rc, _out, err = self.cli("retire", "studio")
        self.assertNotEqual(rc, 0)
        self.assertIn("not a workspace", err)


class ApplyTests(RetireFixture):
    def test_apply_refuses_while_a_reply_is_owed_and_names_it(self) -> None:
        code = self.ask(subject="Ship the patch?")
        self.d.decide_item(code, "option", "A: Ship")
        self.d.drain_deliveries()  # delivered: the agent now owes a close
        self.assertEqual([e["code"] for e in deck_views.load_owed(
            self.d.conn, now_dt=dt.datetime.now(dt.timezone.utc), owner="personal")["owed"]], [code])
        before = self.cfg.read_bytes()
        rc, _out, err = self.cli("retire", "personal", "--apply")
        self.assertNotEqual(rc, 0)
        self.assertIn("replies still owed", err)
        self.assertIn(code, err)
        self.assertEqual(self.cfg.read_bytes(), before)
        self.assertFalse((self.state / "retired-workspaces" / "personal.json").exists())

    def test_apply_then_restore_round_trips_the_config_exactly(self) -> None:
        before = self.cfg.read_bytes()
        rc, out, err = self.cli("retire", "personal", "--apply", "--json")
        self.assertEqual(rc, 0, err)
        res = json.loads(out)
        self.assertTrue(res["applied"])
        after = json.loads(self.cfg.read_text())
        self.assertEqual([w["id"] for w in after["workspaces"]], ["ops", "product"])
        self.assertEqual(after["runtime"]["routines"], [])
        self.assertEqual(oct(self.cfg.stat().st_mode & 0o777), "0o600")
        record = self.state / "retired-workspaces" / "personal.json"
        self.assertEqual(json.loads(record.read_text())["config_before"].encode(), before)
        self.assertEqual(workspace_retire.retired_ids(["ops", "product"]), frozenset({"personal"}))

        rc, out, err = self.cli("retire", "personal", "--apply")
        self.assertIn("already retired", err)

        rc, out, err = run_cli(["workspace", "restore", "personal"])
        self.assertEqual(rc, 0, err)
        self.assertIn("byte for byte", out)
        self.assertEqual(self.cfg.read_bytes(), before)
        self.assertFalse(record.exists())
        self.assertEqual(workspace_retire.retired_ids(["ops", "personal", "product"]), frozenset())
        rc, _out, err = run_cli(["workspace", "restore", "personal"])
        self.assertIn("no retire record", err)

    def test_restore_after_a_later_config_edit_puts_the_entry_back_in_place(self) -> None:
        self.assertEqual(self.cli("retire", "personal", "--apply")[0], 0)
        edited = json.loads(self.cfg.read_text())
        edited["owner_name"] = "Sam"
        self.cfg.write_text(json.dumps(edited), encoding="utf-8")
        rc, out, err = run_cli(["workspace", "restore", "personal", "--json"])
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["mode"], "merged")
        now = json.loads(self.cfg.read_text())
        self.assertEqual([w["id"] for w in now["workspaces"]], ["ops", "personal", "product"])
        self.assertEqual(now["owner_name"], "Sam")
        self.assertEqual(now["runtime"]["routines"], [{"owner": "personal", "snapshot": "/srv/p/routines.json"}])

    def test_apply_resolves_the_workspace_alerts_and_cards_stay_readable_and_inert(self) -> None:
        card = self.ask(subject="Pick a vendor")
        alert = self.alert("personal", "uptime:site", "Site down")
        guard = self.alert("ops", "agent:personal-orchestrator:blocked", "Agent needs attention")
        rc, out, err = self.cli("retire", "personal", "--apply", "--json")
        self.assertEqual(rc, 0, err)
        self.assertEqual(sorted(json.loads(out)["resolved_alerts"]), sorted([alert, guard]))
        self.assertEqual((self.severity(alert), self.severity(guard)), ("resolved", "resolved"))
        # What a restart on the new config leaves: the card is still there to read, and refuses every write.
        with mock.patch.dict(desk_d.OWNERS):
            del desk_d.OWNERS["personal"]
            row = self.d.conn.execute("SELECT owner, subject, status FROM items WHERE code = ?", (card,)).fetchone()
            self.assertEqual(tuple(row), ("personal", "Pick a vendor", "open"))
            rc, out, _err = run_cli(["show", card, "--owner", "personal", "--db", str(self.db_path), "--json"])
            self.assertEqual(rc, 0)
            self.assertIn("Pick a vendor", out)
            with self.assertRaisesRegex(ValueError, "read-only"):
                self.d._writable_row(card)


GATE = r"""
import json, sys
biz, flag = sys.argv[1], sys.argv[2]
if flag == "--list":
    print(json.dumps({"result": {"agents": []}}))
    raise SystemExit(0)
if sys.argv[3] == "personal-orchestrator":
    raise SystemExit(1)  # offline
print(json.dumps({"result": {"agent": {"agent_status": "idle", "agent": "claude"}}}))
"""

PROBE = r"""
import json, shutil, system_status
from unittest.mock import patch
which = shutil.which
with patch.object(shutil, "which", lambda name: which("fixture-" + name)):
    fleet = system_status.collect_fleet()
print(json.dumps({"alerts": system_status.fleet_health_alerts(fleet), "names": [a["name"] for a in fleet]}))
"""


class RetiredAlertsStopTests(RetireFixture):
    def _bin(self, name, body):
        bdir = self.root / "bin"
        bdir.mkdir(exist_ok=True)
        path = bdir / ("fixture-" + name)
        path.write_text(f"#!{sys.executable}\n" + textwrap.dedent(body), encoding="utf-8")
        path.chmod(0o755)
        return bdir

    def _probe(self, *, single_user: bool):
        """A fresh process on the config as it stands: what a Steer restart computes for the System tile."""
        cfg = json.loads(self.cfg.read_text())
        cfg["runtime"]["single_user"] = single_user
        probe_cfg = self.root / "probe.config.json"
        probe_cfg.write_text(json.dumps(cfg), encoding="utf-8")
        probe_cfg.chmod(0o600)
        env = {"PATH": str(self.root / "bin"), "HOME": str(self.root), "STEER_CONFIG": str(probe_cfg),
               "STEER_STATE_DIR": str(self.state), "PYTHONPATH": str(ROOT), "STEER_TEST_ISOLATION": "1"}
        out = subprocess.run([sys.executable, "-c", PROBE], env=env, capture_output=True, text=True, timeout=60,
                             cwd=str(self.root))
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_orchestrator_offline_alert_stops_after_retire_and_restart(self) -> None:
        self._bin("gate-prompt", GATE)
        before = self._probe(single_user=False)
        self.assertIn(["crit", "Personal orchestrator offline"], before["alerts"])
        self.assertEqual(self.cli("retire", "personal", "--apply")[0], 0)
        after = self._probe(single_user=False)
        self.assertNotIn("personal-orchestrator", after["names"])
        self.assertEqual([a for a in after["alerts"] if "Personal" in a[1]], [])

    def test_leftover_local_terminal_of_a_retired_workspace_raises_nothing(self) -> None:
        self._bin("hc", r"""
            import json, sys
            # product-orchestrator is live too: a configured orchestrator hc does not list would be down (missing).
            terms = {"t1": "ops-orchestrator", "t2": "personal-orchestrator", "t3": "product-orchestrator"}
            if sys.argv[1] == "ls":
                print(json.dumps({"terminals": [{"name": n, "address": a, "agent": "claude"} for a, n in terms.items()]}))
            else:
                addr = sys.argv[2]
                fg = {"name": "claude", "argv": ["claude"]} if addr != "t2" else {"name": "bash", "argv": ["bash"]}
                print(json.dumps({"address": addr, "name": terms[addr], "state": "live", "foreground": fg,
                                  "status": {"app": "claude" if addr != "t2" else "", "state": "idle"}}))
        """)
        self.assertEqual(self.cli("retire", "personal", "--apply")[0], 0)
        after = self._probe(single_user=True)
        self.assertIn("ops-orchestrator", after["names"])
        self.assertNotIn("personal-orchestrator", after["names"])
        self.assertEqual(after["alerts"], [])

    def test_blocked_agent_guard_skips_a_retired_workspace_terminal(self) -> None:
        self.assertEqual(self.cli("retire", "personal", "--apply")[0], 0)
        cfg = {"local_owner": "ops", "system_owner": "ops", "runtime": {"rescuers": []},
               "workspaces": [{"id": "ops"}, {"id": "product"}]}
        states = {"personal-orchestrator": "blocked", "ops-orchestrator": "blocked"}
        sent = []
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(steer_guards, "agent_states", return_value=states))
            stack.enter_context(mock.patch.object(steer_guards, "living_alert",
                                                  side_effect=lambda _c, _p, key, *a, **k: sent.append(key)))
            stack.enter_context(mock.patch.object(steer_guards, "blocked_threshold", return_value=60))
            steer_guards.check_agent_blocked(cfg, db_path=self.db_path, now=1_000_000)
            steer_guards.check_agent_blocked(cfg, db_path=self.db_path, now=1_000_120)
        self.assertEqual(sent, ["agent:ops-orchestrator:blocked"])
        with closing(sqlite3.connect(self.db_path)) as conn:
            tracked = json.loads(conn.execute("SELECT value FROM meta WHERE key = 'agent_blocked'").fetchone()[0])
        self.assertNotIn("personal-orchestrator", tracked["agents"])

    def test_retire_resolves_a_down_alert_and_restore_lets_a_new_outage_card_again(self) -> None:
        key = "agent:personal:personal-orchestrator:down"
        down = [{"name": "personal-orchestrator", "owner": "personal", "state": "finished", "app": "",
                 "role_kind": "orchestrator"}]

        def guard(start, workspaces=("ops", "personal", "product")):
            cfg = {"local_owner": "ops", "system_owner": "ops", "runtime": {},
                   "workspaces": [{"id": w} for w in workspaces]}
            for now in range(start, start + 360, 60):
                steer_guards.check_roles_down(cfg, db_path=self.db_path, now=now, fleet=down)

        with mock.patch.object(steer_cli, "push_new_local_card", return_value={}) as push:
            guard(1_000_000)
            self.assertEqual(self.alert_severity("ops", key), "watch")
            rc, out, err = self.cli("retire", "personal", "--apply", "--json")
            self.assertEqual(rc, 0, err)
            self.assertIn(("ops", key), {(a["owner"], a["key"]) for a in json.loads(out)["open_alerts"]})
            self.assertEqual(self.alert_severity("ops", key), "resolved")
            guard(1_000_360, ("ops", "personal", "product"))  # a server still on the old config stays quiet
            guard(1_000_720, ("ops", "product"))
            self.assertEqual((self.alert_severity("ops", key), push.call_count), ("resolved", 1))
            with closing(sqlite3.connect(self.db_path)) as conn:
                tracked = json.loads(conn.execute("SELECT value FROM meta WHERE key = 'agent_down'").fetchone()[0])
            self.assertEqual(tracked["roles"], {})
            self.assertEqual(self.cli("restore", "personal")[0], 0)
            guard(1_001_080)
            self.assertEqual((self.alert_severity("ops", key), push.call_count), ("watch", 2))


class BoundStateTests(RetireFixture):
    """Security round 1: the checks run on the state Steer serves, and a check that cannot run blocks."""

    def test_there_is_no_alternate_database(self) -> None:
        rc, _out, err = self.cli("retire", "personal", "--db", str(self.root / "elsewhere.db"))
        self.assertEqual(rc, 2, "--db is not an option of steer workspace")
        self.assertIn("unrecognized arguments", err)

    def test_a_missing_database_refuses_instead_of_passing(self) -> None:
        self.d.close()
        self.db_path.rename(self.root / "moved.db")
        before = self.cfg.read_bytes()
        for argv in (("retire", "personal"), ("retire", "personal", "--apply")):
            rc, _out, err = self.cli(*argv)
            self.assertEqual(rc, 1)
            self.assertIn("database is not at", err)
        self.assertEqual(self.cfg.read_bytes(), before)

    def test_an_unreadable_playbooks_file_blocks(self) -> None:
        pb_dir = tempfile.TemporaryDirectory(prefix="steer-retire-test-", dir=Path.home())
        self.addCleanup(pb_dir.cleanup)
        os.chmod(pb_dir.name, 0o700)
        bad = Path(pb_dir.name) / "playbooks.toml"
        bad.write_text("[playbooks\n", encoding="utf-8")
        bad.chmod(0o600)
        os.environ["STEER_PLAYBOOKS_PATH"] = str(bad)
        rc, out, _err = self.cli("retire", "personal", "--json")
        self.assertEqual(rc, 1)
        self.assertIn("playbooks", {b["what"] for b in json.loads(out)["blockers"]})
        rc, _out, err = self.cli("retire", "personal", "--apply")
        self.assertIn("Playbooks file could not be read", err)

    def test_an_owed_reply_that_appears_after_the_plan_is_caught_by_the_final_check(self) -> None:
        code = self.ask(subject="Ship the patch?")
        real_plan = workspace_retire._plan

        def plan_then_answer(*a, **k):
            res = real_plan(*a, **k)  # clean when planned ...
            self.d.decide_item(code, "option", "A: Ship")  # ... and a live server answers right after
            return res

        before = self.cfg.read_bytes()
        with mock.patch.object(workspace_retire, "_plan", plan_then_answer):
            rc, _out, err = self.cli("retire", "personal", "--apply")
        self.assertEqual(rc, 1)
        self.assertIn("appeared during the check", err)
        self.assertEqual(self.cfg.read_bytes(), before)
        self.assertEqual(self.fence_count(), 0)
        self.assertEqual(os.listdir(self.state / "retired-workspaces"), [".lock"])

    def test_the_fence_refuses_new_obligations_from_a_writer_on_the_old_config(self) -> None:
        card = self.ask(subject="Pick a vendor")
        self.assertEqual(self.cli("retire", "personal", "--apply")[0], 0)
        # This process still has the old config loaded, exactly like a server that was not restarted yet.
        self.assertIn("personal", desk_d.OWNERS)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "retired from Steer"):
            self.d.decide_item(card, "option", "A: Ship")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "retired from Steer"):
            self.ask(subject="Another one")
        self.assertEqual(self.d.create_item(owner="product", kind="question", subject="Fine", body="Ready.",
                                            options=AB)["code"][:1], "P")
        self.assertEqual(self.cli("restore", "personal")[0], 0)
        self.assertEqual(self.fence_count(), 0)
        self.d.decide_item(card, "option", "A: Ship")


class RecoverableTests(RetireFixture):
    """Security round 2: one run at a time, and a run that fails part way leaves nothing changed and can retry."""

    def test_a_failed_config_publish_puts_everything_back_and_a_retry_succeeds(self) -> None:
        alert = self.alert("personal", "uptime:site", "Site down")
        before = self.cfg.read_bytes()
        with mock.patch.object(workspace_retire._Config, "publish", side_effect=OSError("disk full")):
            rc, _out, err = self.cli("retire", "personal", "--apply")
        self.assertEqual(rc, 1)
        self.assertIn("everything was put back", err)
        self.assertEqual(self.cfg.read_bytes(), before)
        self.assertEqual(self.severity(alert), "urgent", "the Alert is raised again, as it was")
        self.assertEqual(self.fence_count(), 0)
        self.assertEqual(os.listdir(self.state / "retired-workspaces"), [".lock"])
        rc, _out, err = self.cli("retire", "personal", "--apply")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.severity(alert), "resolved")

    def test_an_interrupted_run_is_rolled_back_by_the_next_retire_or_restore(self) -> None:
        alert = self.alert("personal", "uptime:site", "Site down")
        before = self.cfg.read_bytes()

        class Killed(BaseException):
            pass

        for follow_up in (("retire", "personal", "--apply"), ("restore", "personal")):
            # The process dies while it is putting things back after a failed publish.
            with mock.patch.object(workspace_retire._Config, "publish", side_effect=OSError("disk full")), \
                    mock.patch.object(workspace_retire, "_undo_in_db", side_effect=Killed()):
                with self.assertRaises(Killed):
                    self.cli("retire", "personal", "--apply")
            # What a kill leaves: the pending record, the fence, the resolved Alert, the old config.
            self.assertTrue((self.state / "retired-workspaces" / "personal.json").exists())
            self.assertGreater(self.fence_count(), 0)
            self.assertEqual(self.severity(alert), "resolved")
            rc, out, err = self.cli(*follow_up)
            self.assertEqual(rc, 0, err)
            if follow_up[0] == "restore":
                self.assertIn("rolled back", out)
                self.assertEqual(self.cfg.read_bytes(), before)
                self.assertEqual(self.fence_count(), 0)
                self.assertEqual(self.severity(alert), "urgent")
            else:
                self.assertNotIn('"personal"', self.cfg.read_text())
                self.assertEqual(self.cli("restore", "personal")[0], 0)
                self.alert("personal", "uptime:site", "Site down")

    def test_one_run_at_a_time(self) -> None:
        import fcntl

        rdir = self.state / "retired-workspaces"
        rdir.mkdir(mode=0o700)
        with open(rdir / ".lock", "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            for argv in (("retire", "personal", "--apply"), ("restore", "personal")):
                rc, _out, err = self.cli(*argv)
                self.assertEqual(rc, 1)
                self.assertIn("another workspace retire or restore is running", err)
        self.assertEqual(self.fence_count(), 0)


class SecondRoundTests(RetireFixture):
    """Security round on 62e3428: a failure after the rename keeps a recoverable state, the record stays small
    whatever the Alerts hold, and the fence covers retries and claims."""

    def _publish_then_fail(self):
        real = workspace_retire._Config.publish

        def publish(conf, new_data):
            real(conf, new_data)  # the rename happened ...
            raise OSError("fsync of the config directory failed")  # ... and its directory fsync did not

        return mock.patch.object(workspace_retire._Config, "publish", publish)

    def test_a_failure_after_the_rename_keeps_record_and_fence_and_restore_or_retry_completes(self) -> None:
        alert = self.alert("personal", "uptime:site", "Site down")
        before = self.cfg.read_bytes()
        record = self.state / "retired-workspaces" / "personal.json"
        for finish in (("restore", "personal"), ("retire", "personal", "--apply")):
            with self._publish_then_fail():
                rc, _out, err = self.cli("retire", "personal", "--apply")
            self.assertEqual(rc, 1)
            self.assertIn("may not be on disk yet", err)
            self.assertNotIn('"personal"', self.cfg.read_text(), "the new config was published")
            self.assertEqual(json.loads(record.read_text())["state"], "pending")
            self.assertGreater(self.fence_count(), 0)
            self.assertEqual(self.severity(alert), "resolved")
            rc, out, err = self.cli(*finish)
            self.assertEqual(rc, 0, err)
            if finish[0] == "restore":
                self.assertEqual(self.cfg.read_bytes(), before)
                self.assertEqual(self.fence_count(), 0)
                self.assertFalse(record.exists())
            else:
                self.assertIn("Finished retiring personal", out)
                self.assertEqual(json.loads(record.read_text())["state"], "applied")
                self.assertGreater(self.fence_count(), 0)
                self.assertEqual(self.cli("restore", "personal")[0], 0)
                self.assertEqual(self.cfg.read_bytes(), before)

    def test_a_failed_restore_publish_keeps_record_and_fence_and_a_second_restore_finishes(self) -> None:
        before = self.cfg.read_bytes()
        self.assertEqual(self.cli("retire", "personal", "--apply")[0], 0)
        with self._publish_then_fail():
            rc, _out, err = self.cli("restore", "personal")
        self.assertEqual(rc, 1)
        self.assertIn("run `steer workspace restore personal` again", err)
        self.assertEqual(self.cfg.read_bytes(), before)
        self.assertGreater(self.fence_count(), 0)
        rc, out, err = self.cli("restore", "personal")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.fence_count(), 0)
        self.assertFalse((self.state / "retired-workspaces" / "personal.json").exists())

    def _many_alerts(self, n):
        body = "Still failing. " * 120
        context = "## Detail\n" + "\n".join(f"- Probe {i}: timeout after 30 seconds" for i in range(80))
        for i in range(n):
            key = f"uptime:site-{i}"
            self.d.upsert_alert_item(owner="personal", alert_key=key, subject=f"Site {i} down", body=body,
                                     context=context, alert_meta={"alert_key": key, "severity": "urgent"})

    def test_245_large_alerts_keep_the_record_small_and_restore_round_trips(self) -> None:
        self._many_alerts(245)
        before = self.cfg.read_bytes()
        rc, out, err = self.cli("retire", "personal", "--apply", "--json")
        self.assertEqual(rc, 0, err)
        self.assertEqual(len(json.loads(out)["resolved_alerts"]), 245)
        record = self.state / "retired-workspaces" / "personal.json"
        self.assertLess(record.stat().st_size, 64 * 1024)
        rc, _out, err = self.cli("restore", "personal")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.cfg.read_bytes(), before)

    def test_245_large_alerts_are_put_back_whole_when_the_publish_fails(self) -> None:
        self._many_alerts(245)
        rows_before = self.d.conn.execute("SELECT * FROM items WHERE owner = 'personal' ORDER BY id").fetchall()
        with mock.patch.object(workspace_retire._Config, "publish", side_effect=OSError("disk full")):
            rc, _out, err = self.cli("retire", "personal", "--apply")
        self.assertEqual(rc, 1)
        self.assertIn("everything was put back", err)
        rows_after = self.d.conn.execute("SELECT * FROM items WHERE owner = 'personal' ORDER BY id").fetchall()
        self.assertEqual([tuple(r) for r in rows_after], [tuple(r) for r in rows_before])
        self.assertIsNone(self.d.conn.execute("SELECT 1 FROM meta WHERE key LIKE 'workspace_retire_alerts:%'").fetchone())

    def test_a_record_over_the_read_limit_is_refused_before_any_change(self) -> None:
        alert = self.alert("personal", "uptime:site", "Site down")
        before = self.cfg.read_bytes()
        with mock.patch.object(workspace_retire, "MAX_RECORD_BYTES", 512):
            rc, _out, err = self.cli("retire", "personal", "--apply")
        self.assertEqual(rc, 1)
        self.assertIn("over the 512-byte limit", err)
        self.assertEqual(self.cfg.read_bytes(), before)
        self.assertEqual((self.fence_count(), self.severity(alert)), (0, "urgent"))
        self.assertFalse((self.state / "retired-workspaces" / "personal.json").exists())

    def _failed_delivery(self, owner):
        now = desk_d.iso_utc(dt.datetime.now(dt.timezone.utc))
        with self.d.conn:
            cur = self.d.conn.execute(
                "INSERT INTO deliveries (owner, target_agent, prompt_text, status, attempts, last_error, created_at) "
                "VALUES (?, ?, 'Status nudge', 'failed', 3, 'gate down', ?)", (owner, f"{owner}-orchestrator", now))
        return cur.lastrowid

    def test_the_fence_covers_retry_retry_all_and_claims_but_not_other_workspaces(self) -> None:
        mine = self._failed_delivery("personal")
        theirs = self._failed_delivery("product")
        self.assertEqual(self.cli("retire", "personal", "--apply")[0], 0)
        self.assertIn("personal", desk_d.OWNERS, "an already-running Desk on the old config")
        with self.assertRaises(KeyError):
            self.d.retry_delivery(mine)
        self.d.retry_all_deliveries()
        status = lambda i: self.d.conn.execute("SELECT status FROM deliveries WHERE id = ?", (i,)).fetchone()[0]
        self.assertEqual((status(mine), status(theirs)), ("failed", "queued"))
        with self.d.conn:
            claimed = self.d.conn.execute("UPDATE deliveries SET status = 'sending' WHERE id IN (?, ?)", (mine, theirs)).rowcount
        self.assertEqual(claimed, 1)
        self.assertEqual((status(mine), status(theirs)), ("failed", "sending"))
        self.assertEqual(self.cli("restore", "personal")[0], 0)
        self.d.retry_delivery(mine)
        self.assertEqual(status(mine), "queued")


class DurabilityTests(RetireFixture):
    """Security round on df6cd174: with the config directory's fsync failing (EIO) every attempt during the fault
    exits nonzero and keeps the record and every fence; the first attempt after it clears finishes."""

    @contextlib.contextmanager
    def config_dir_eio(self):
        target = os.stat(self.cfg.parent).st_ino
        real = os.fsync

        def fsync(fd):
            if os.fstat(fd).st_ino == target:
                raise OSError(5, "Input/output error")
            return real(fd)

        with mock.patch.object(os, "fsync", fsync):
            yield

    def evidence(self):
        record = self.state / "retired-workspaces" / "personal.json"
        return (json.loads(record.read_text())["state"] if record.exists() else None, self.fence_count())

    def test_retire_under_a_persistent_fault_never_finishes_or_releases_until_it_clears(self) -> None:
        before = self.cfg.read_bytes()
        with self.config_dir_eio():
            rc, _out, err = self.cli("retire", "personal", "--apply")
            self.assertEqual(rc, 1)
            self.assertIn("may not be on disk yet", err)
            self.assertEqual(self.evidence(), ("pending", 7))
            for argv in (("retire", "personal", "--apply"), ("restore", "personal"), ("restore", "personal")):
                rc, _out, err = self.cli(*argv)
                self.assertEqual(rc, 1, argv)
                self.assertIn("could not be synced to disk", err)
                self.assertEqual(self.evidence(), ("pending", 7), argv)
        rc, _out, err = self.cli("restore", "personal")
        self.assertEqual(rc, 0, err)
        self.assertEqual(self.cfg.read_bytes(), before)
        self.assertEqual(self.evidence(), (None, 0))

    def test_retry_finishes_a_retire_once_the_fault_clears(self) -> None:
        with self.config_dir_eio():
            self.assertEqual(self.cli("retire", "personal", "--apply")[0], 1)
            self.assertEqual(self.cli("retire", "personal", "--apply")[0], 1)
            self.assertEqual(self.evidence(), ("pending", 7))
        rc, out, err = self.cli("retire", "personal", "--apply")
        self.assertEqual(rc, 0, err)
        self.assertIn("Finished retiring personal", out)
        self.assertEqual(self.evidence(), ("applied", 7))

    def test_restore_under_a_persistent_fault_keeps_the_fences_until_it_clears(self) -> None:
        before = self.cfg.read_bytes()
        self.assertEqual(self.cli("retire", "personal", "--apply")[0], 0)
        # The reviewed case: restore's rename lands and its directory fsync fails ...
        with SecondRoundTests._publish_then_fail(self):
            rc, _out, _err = self.cli("restore", "personal")
        self.assertEqual(rc, 1)
        self.assertEqual(self.cfg.read_bytes(), before, "the restored config is visible, not yet durable")
        self.assertEqual(self.evidence(), ("applied", 7))
        with self.config_dir_eio():  # ... and every fsync of that directory keeps failing.
            for _ in range(2):
                rc, _out, err = self.cli("restore", "personal")
                self.assertEqual(rc, 1)
                self.assertIn("could not be synced to disk", err)
                self.assertEqual(self.evidence(), ("applied", 7))
        rc, out, err = self.cli("restore", "personal", "--json")
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["mode"], "cleared")
        self.assertEqual(self.evidence(), (None, 0))
        self.assertEqual(self.cfg.read_bytes(), before)


class ExactOwnerAlertTests(RetireFixture):
    """Security round 3: an Alert is resolved by its exact owner and key, never another workspace's twin."""

    def test_twins_with_the_same_key_in_two_workspaces(self) -> None:
        self.alert("personal", "uptime:site", "Site down")
        self.alert("product", "uptime:site", "Site down")
        self.alert("ops", "agent:personal-orchestrator:blocked", "Agent needs attention")
        self.alert("ops", "agent:product-orchestrator:blocked", "Agent needs attention")
        rc, out, err = self.cli("retire", "personal", "--apply", "--json")
        self.assertEqual(rc, 0, err)
        self.assertEqual({(a["owner"], a["key"]) for a in json.loads(out)["open_alerts"]},
                         {("personal", "uptime:site"), ("ops", "agent:personal-orchestrator:blocked")})
        self.assertEqual(self.alert_severity("personal", "uptime:site"), "resolved")
        self.assertEqual(self.alert_severity("product", "uptime:site"), "urgent")
        self.assertEqual(self.alert_severity("ops", "agent:personal-orchestrator:blocked"), "resolved")
        self.assertEqual(self.alert_severity("ops", "agent:product-orchestrator:blocked"), "urgent")
        # Restore can run with the other workspace's twin still open, and touches neither.
        self.assertEqual(self.cli("restore", "personal")[0], 0)
        self.assertEqual(self.alert_severity("product", "uptime:site"), "urgent")


class CustodyTests(RetireFixture):
    """Security round 4: records and config are read through checked descriptors, and restore writes only the
    config Steer reads."""

    def retired(self):
        self.assertEqual(self.cli("retire", "personal", "--apply")[0], 0)
        return self.state / "retired-workspaces" / "personal.json"

    def test_a_record_that_others_can_read_or_a_linked_record_is_refused(self) -> None:
        record = self.retired()
        record.chmod(0o644)
        rc, _out, err = self.cli("restore", "personal")
        self.assertEqual(rc, 1)
        self.assertIn("must be private", err)
        record.chmod(0o600)
        moved = self.root / "record.json"
        record.rename(moved)
        record.symlink_to(moved)
        rc, _out, err = self.cli("restore", "personal")
        self.assertEqual(rc, 1)
        self.assertNotIn('"personal"', self.cfg.read_text())

    def test_a_linked_or_shared_record_dir_is_refused(self) -> None:
        rdir = self.state / "retired-workspaces"
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir(mode=0o700)
        rdir.symlink_to(elsewhere)
        rc, _out, err = self.cli("retire", "personal", "--apply")
        self.assertEqual(rc, 1)
        self.assertIn("not a plain directory", err)
        rdir.unlink()
        rdir.mkdir(mode=0o755)
        rc, _out, err = self.cli("retire", "personal", "--apply")
        self.assertEqual(rc, 1)
        self.assertIn("must be private", err)
        self.assertIn('"personal"', self.cfg.read_text())

    def test_restore_writes_only_the_config_steer_reads(self) -> None:
        record = self.retired()
        doc = json.loads(record.read_text())
        decoy = self.root / "decoy.json"
        decoy.write_text("{}", encoding="utf-8")
        doc["config_path"] = str(decoy)
        record.write_text(json.dumps(doc), encoding="utf-8")
        rc, _out, err = self.cli("restore", "personal")
        self.assertEqual(rc, 1)
        self.assertIn("names another config file", err)
        self.assertEqual(decoy.read_text(), "{}")
        self.assertNotIn('"personal"', self.cfg.read_text())

    def test_a_group_writable_config_is_refused(self) -> None:
        self.cfg.chmod(0o664)
        rc, _out, err = self.cli("retire", "personal", "--apply")
        self.assertEqual(rc, 1)
        self.assertIn("must not be group- or world-writable", err)


class TerminalOwnershipTests(unittest.TestCase):
    def test_longest_workspace_prefix_owns_a_terminal(self) -> None:
        ids = ["studio", "studio-two", "ops"]
        self.assertEqual(workspace_retire.terminal_workspace("studio-two-orchestrator", ids), "studio-two")
        self.assertEqual(workspace_retire.terminal_workspace("studio-proj-x", ids), "studio")
        self.assertIsNone(workspace_retire.terminal_workspace("studious", ids))


if __name__ == "__main__":
    unittest.main()
