"""`steer sessions stale`: what counts as finished, whose it is, and that it never changes anything."""
import contextlib
import io
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest import mock

import agent_sessions
import restart_check
import steer_cli

NOW = 1_800_000_000
HOUR = 3600
CONFIG = {"local_owner": "ops", "runtime": {"single_user": True, "rescuers": ["standby"]},
          "workspaces": [{"id": "ops", "orchestrator": "ops-orchestrator"},
                         {"id": "shop", "orchestrator": "shop-orchestrator"},
                         {"id": "shop-east", "orchestrator": "shop-east-orchestrator"}]}


def term(name, state="done", quiet=30 * HOUR, pid=None, **over):
    return {"name": name, "address": "t1", "state": "live", "pid": pid, "created_ms": (NOW - 50 * HOUR) * 1000,
            "status_ms": (NOW - quiet) * 1000, "status": {"state": state} if state else None, **over}


class SessionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.run = mock.Mock(side_effect=AssertionError("no command may run"))
        self.machine = restart_check.Machine(home=root, environ={}, proc_root=root / "proc", state_dir=root,
                                             run=self.run, clock=lambda: NOW)
        for pid, parent, pages in ((10, 1, 100), (11, 10, 50), (12, 11, 25), (20, 1, 7)):
            fields = ["S", str(parent), *["0"] * 19, str(pages)]
            (root / f"proc/{pid}").mkdir(parents=True)
            (root / f"proc/{pid}/stat").write_text(f"{pid} (a ) b) " + " ".join(fields))

    def read(self, terms, config=CONFIG, **kw):
        with mock.patch.object(restart_check, "_herdr_running", return_value=True), \
                mock.patch.object(agent_sessions.herdr_recovery, "_registry", return_value=terms), \
                mock.patch("role_contract.roles_root", return_value=self.machine.home / "none"):
            return agent_sessions.sessions(config, m=self.machine, **kw)

    def test_only_quiet_finished_task_sessions_are_listed(self):
        rows = self.read([
            term("shop-fix-1", pid=10), term("shop-east-fix", state="idle"), term("shop-busy", state="working"),
            term("shop-asks", state="blocked"), term("shop-new", quiet=HOUR), term("shop-odd", state=None),
            term("shop-orchestrator"), term("standby"), term("shop-kept", keep=True),
            term("shop-gone", state="done", status_ms=None), {**term("shop-closed"), "state": "finished"},
        ])
        self.assertEqual(len(rows), 10)
        found = agent_sessions.stale(rows, 12)
        self.assertEqual([(r["name"], r["owner"]) for r in found], [("shop-fix-1", "shop"), ("shop-east-fix", "shop-east")])
        self.assertEqual((found[0]["age_seconds"], found[0]["idle_seconds"]), (50 * HOUR, 30 * HOUR))
        self.run.assert_not_called()

    def test_memory_is_the_whole_process_tree_and_unknown_is_never_zero(self):
        rows = {r["name"]: r for r in self.read([term("shop-a", pid=10), term("shop-b", pid=999), term("ops-c", pid=20)])}
        page = agent_sessions.os.sysconf("SC_PAGE_SIZE")
        self.assertEqual(rows["shop-a"]["memory_bytes"], 175 * page)
        self.assertIsNone(rows["shop-b"]["memory_bytes"])
        self.assertIn("unknown", agent_sessions.text([rows["shop-b"]], 3, 12))
        self.assertEqual(agent_sessions.by_owner(list(rows.values())),
                         {"shop": {"memory_bytes": 175 * page, "sessions": 2}, "ops": {"memory_bytes": 7 * page, "sessions": 1}})

    def test_the_account_owns_its_sessions_on_a_multi_account_install(self):
        multi = {**CONFIG, "runtime": {}}
        self.assertEqual([r["owner"] for r in self.read([term("ops-fix")], multi, account_owner="shop")], ["shop"])
        self.assertEqual([r["owner"] for r in self.read([term("shop-fix")], multi)], ["ops"])

    def test_an_unreadable_list_is_an_error_not_an_empty_list(self):
        with self.assertRaisesRegex(restart_check.RestartCheckError, "cannot read"):
            self.read(None)
        with mock.patch.object(restart_check, "_herdr_running", return_value=False), \
                self.assertRaisesRegex(restart_check.RestartCheckError, "not running"):
            agent_sessions.sessions(CONFIG, m=self.machine)

    def test_cli_json_and_text_for_the_operator_and_a_workspace_account(self):
        rows = self.read([term("shop-fix-1", pid=10), term("shop-busy", state="working")])
        business = steer_cli.ALLOWLISTED_BUSINESSES
        user = next(iter(business), None)
        for caller in filter(None, (steer_cli.OPERATOR_USERNAME, user and f"{user}-agent")):
            with self.subTest(caller=caller), mock.patch.object(agent_sessions, "sessions", return_value=rows) as read:
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(steer_cli.main(["sessions", "stale", "--json"], override_user=caller), 0)
                report = json.loads(out.getvalue())
                self.assertEqual((report["read_only"], report["open_sessions"], len(report["stale"])), (True, 2, 1))
                self.assertEqual(set(report["stale"][0]) >= {"age_seconds", "idle_seconds", "memory_bytes", "owner"}, True)
                self.assertEqual(read.call_args.kwargs["account_owner"], None if caller == steer_cli.OPERATOR_USERNAME else user)
        with mock.patch.object(agent_sessions, "sessions", return_value=rows), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            steer_cli.main(["sessions", "stale"], override_user=steer_cli.OPERATOR_USERNAME)
        self.assertRegex(out.getvalue(), r"shop-fix-1 +shop +done +2d +30h ago +\d+ MB")
        self.assertIn("Nothing was closed", out.getvalue())

    def test_the_module_holds_no_way_to_change_a_session(self):
        source = Path(agent_sessions.__file__).read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"subprocess|os\.kill|\.run\(|unlink|write_|signal", source))


if __name__ == "__main__":
    unittest.main()
