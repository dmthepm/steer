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

    def cli(self, *argv):
        return run_cli(["workspace", *argv, "--db", str(self.db_path)])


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
        self.assertFalse((self.state / "retired-workspaces").exists())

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
import json, system_status
fleet = system_status.collect_fleet()
print(json.dumps({"alerts": system_status.fleet_health_alerts(fleet), "names": [a["name"] for a in fleet]}))
"""


class RetiredAlertsStopTests(RetireFixture):
    def _bin(self, name, body):
        bdir = self.root / "bin"
        bdir.mkdir(exist_ok=True)
        path = bdir / name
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
               "STEER_STATE_DIR": str(self.state), "PYTHONPATH": str(ROOT)}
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
            terms = {"t1": "ops-orchestrator", "t2": "personal-orchestrator"}
            if sys.argv[1] == "ls":
                print(json.dumps({"terminals": [{"name": n, "address": a, "agent": "claude"} for a, n in terms.items()]}))
            else:
                addr = sys.argv[2]
                fg = {"name": "claude", "argv": ["claude"]} if addr == "t1" else {"name": "bash", "argv": ["bash"]}
                print(json.dumps({"address": addr, "name": terms[addr], "state": "live", "foreground": fg,
                                  "status": {"app": "claude" if addr == "t1" else "", "state": "idle"}}))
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


class TerminalOwnershipTests(unittest.TestCase):
    def test_longest_workspace_prefix_owns_a_terminal(self) -> None:
        ids = ["studio", "studio-two", "ops"]
        self.assertEqual(workspace_retire.terminal_workspace("studio-two-orchestrator", ids), "studio-two")
        self.assertEqual(workspace_retire.terminal_workspace("studio-proj-x", ids), "studio")
        self.assertIsNone(workspace_retire.terminal_workspace("studious", ids))


if __name__ == "__main__":
    unittest.main()
