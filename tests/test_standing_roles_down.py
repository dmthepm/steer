"""A standing role that is down raises a 'down' alert; a lane that finished stays quiet.

A business orchestrator whose terminal exited is reported by gate-prompt as agent_status "finished". It used to
raise nothing: neither a System alert (only shell and offline counted as down) nor a card (the agent-blocked guard
only watched blocked or error, and only this account's own hc terminals). Standing roles are the configured
orchestrator and rescuers, picked by owner and exact name together, never by a name prefix or keyword. A rescuer is a
local terminal: another business's row that shares its name is not one. Fixtures are fictional.
"""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import desk_d
import steer_cli
import steer_guards
import system_status

NOW = 1800000000
DOWN_KEY = "agent:harbor:harbor-orchestrator:down"
CONFIG = {"local_owner": steer_cli.LOCAL_OWNER, "runtime": {"single_user": True},
          "workspaces": [{"id": steer_cli.LOCAL_OWNER, "label": "Ops", "letter": "O", "orchestrator": "system-agent"},
                         {"id": "harbor", "label": "Harbor", "letter": "H", "orchestrator": "harbor-orchestrator"},
                         {"id": "quarry", "label": "Quarry", "letter": "Q", "orchestrator": "quarry-orchestrator"},
                         {"id": "ops", "label": "Ops", "letter": "P", "orchestrator": "duty-lead"}]}
DUTY_LEAD = {"ops": {"id": "ops", "orchestrator": "duty-lead"}}
LONG_WS = "longshore-freight-yard-1"  # 24 characters: the longest valid workspace id
LONG_ROLE = "night-watch-standby-" + "a" * 44  # 64 characters: the longest valid role name
LONG_CONFIG = {**CONFIG, "workspaces": CONFIG["workspaces"] + [{"id": LONG_WS, "label": "Longshore", "letter": "L",
                                                                 "orchestrator": LONG_ROLE}]}


def role(name, state, owner="harbor", kind="standing", app=""):
    return {"name": name, "owner": owner, "state": state, "app": app, "role_kind": kind}


ORCH_FINISHED = role("harbor-orchestrator", "finished", kind="orchestrator")
ORCH_LIVE = role("harbor-orchestrator", "idle", kind="orchestrator", app="claude")
LANE_FINISHED = role("harbor-finished-alert", "finished")
RUNNER_FINISHED = role("ops-orchestrator-runner", "finished", owner="ops", kind="task")
# Multi-user: runtime.rescuers names this host's own terminals (local owner ops). Harbor is reached via gate-prompt.
MULTI = {"rescuers": ["standby"]}
STANDBY_LIVE = role("standby", "idle", owner="ops", app="claude")
STANDBY_DOWN = role("standby", "finished", owner="ops")
HARBOR_STANDBY_TASK = role("standby", "finished")  # a finished Harbor task that happens to be named standby


def hc_run(listing, details=None):
    """A stub `hc`: `ls` prints `listing`; `get <addr>` prints that address's detail, else fails."""
    details = details or {}

    def run(argv, **_kw):
        if argv[1] == "ls":
            return subprocess.CompletedProcess(argv, 0, listing, "")
        detail = details.get(argv[2])
        return subprocess.CompletedProcess(argv, 0 if detail else 1, json.dumps(detail or {}), "")
    return run


def collect(listing, details=None, rescuers=(), workspaces=None, *, boot_home=None):
    with tempfile.TemporaryDirectory() as empty_home, \
         mock.patch.object(system_status.Path, "home", return_value=boot_home or Path(empty_home)), \
         mock.patch.object(system_status, "_RT_CFG", {"single_user": True, "rescuers": list(rescuers)}), \
         mock.patch.object(system_status, "_WORKSPACES_BY_ID", workspaces or {"ops": {"id": "ops", "orchestrator": "ops-orchestrator"}}), \
         mock.patch.object(system_status.shutil, "which", return_value="/opt/hc"), \
         mock.patch.object(system_status.Path, "is_file", return_value=True), \
         mock.patch.object(system_status.subprocess, "run", side_effect=hc_run(listing, details)):
        return system_status.collect_fleet()


def write_boot_manifest(home, roles):
    boot = home / ".config" / "herdr-core" / "boot.json"
    boot.parent.parent.mkdir(mode=0o700, exist_ok=True)
    boot.parent.mkdir(mode=0o700, exist_ok=True)
    boot.write_text(json.dumps({"roles": roles}))
    boot.chmod(0o600)


class BareShellFleetTests(unittest.TestCase):
    def collect_terminal(self, name, foreground, launch=None, *, boot_home=None):
        orch = {"name": "harbor-orchestrator", "address": "t1", "agent": "claude"}
        term = {"name": name, "address": "t2"}
        details = {
            "t1": {**orch, "state": "live", "status": {"app": "claude", "state": "idle"},
                   "foreground": {"name": "claude", "argv": ["claude"]}},
            "t2": {**term, "state": "live", "foreground": {"name": foreground[0], "argv": foreground}},
        }
        if launch is not None:
            details["t2"]["argv"] = launch
        return collect(json.dumps({"terminals": [orch, term]}), details,
                       workspaces={"harbor": {"id": "harbor", "orchestrator": orch["name"]}}, boot_home=boot_home)

    def test_running_test_command_never_raises_bare_shell_alert(self):
        for foreground in (["pytest", "-q"], ["bash", "-lc", "pytest -q"], ["bash", "run-tests.sh"],
                           ["fish", "--command=pytest -q"]):
            for launch in (["bash"], ["codex"]):
                with self.subTest(foreground=foreground, launch=launch):
                    fleet = self.collect_terminal("harbor-security-test-runner", foreground, launch)
                    self.assertEqual(system_status.fleet_health_alerts(fleet), [])

    def test_idle_runner_without_agent_launch_stays_quiet(self):
        for name in ("harbor-test-runner", "harbor-security-test-runner", None):
            for launch in (["bash"], None):
                with self.subTest(name=name, launch=launch):
                    fleet = self.collect_terminal(name, ["bash", "-il"], launch)
                    self.assertEqual(system_status.fleet_health_alerts(fleet), [])

    def test_idle_boot_role_alerts_without_launch_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            write_boot_manifest(home, [{"name": "harbor-relay"}])
            for foreground in (["bash", "-il"], ["bash", "-im"], ["zsh", "-f", "-i"]):
                with self.subTest(foreground=foreground):
                    fleet = self.collect_terminal("harbor-relay", foreground, boot_home=home)
                    self.assertEqual(system_status.fleet_health_alerts(fleet), [("warn", "Harbor: 1 role at bare shell")])
            for foreground in (["bash", "-imc", "true"], ["zsh", "-f", "-i", "-c", "true"],
                               ["bash", "-im", "run-tests.sh"], ["zsh", "-f", "-i", "run-tests.sh"]):
                with self.subTest(foreground=foreground):
                    fleet = self.collect_terminal("harbor-relay", foreground, boot_home=home)
                    self.assertEqual(system_status.fleet_health_alerts(fleet), [])
            write_boot_manifest(home, [{"name": "harbor-relay", "enabled": False}])
            disabled = self.collect_terminal("harbor-relay", ["bash", "-il"], boot_home=home)
            self.assertEqual(system_status.fleet_health_alerts(disabled), [])

    def test_idle_agent_task_lane_alerts_from_launch_argv(self):
        for launch in (["/example/bin/codex"], ["sh", "-c", "exec claude"]):
            with self.subTest(launch=launch):
                fleet = self.collect_terminal("harbor-f120", ["bash", "-il"], launch)
                lane = next(a for a in fleet if a["name"] == "harbor-f120")
                self.assertEqual((lane["role_kind"], lane["state"]), ("task", "shell"))
                self.assertEqual(system_status.fleet_health_alerts(fleet), [("warn", "Harbor: 1 role at bare shell")])

    def test_configured_roles_get_probed_before_earlier_boot_names(self):
        orchestrator = "harbor-orchestrator"
        rescuer = "harbor-standby"
        names = [f"harbor-boot-{i:02d}" for i in range(12)] + [orchestrator, rescuer]
        terms = [{"name": name, "address": f"t{i + 1}", "agent": "bash"} for i, name in enumerate(names)]
        details = {term["address"]: {**term, "state": "live", "foreground": {"name": "bash", "argv": ["bash", "-il"]}}
                   for term in terms}
        workspaces = {"harbor": {"id": "harbor", "orchestrator": orchestrator}}
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            write_boot_manifest(home, [{"name": name} for name in names])
            fleet = collect(json.dumps({"terminals": terms}), details, rescuers=[rescuer],
                            workspaces=workspaces, boot_home=home)
        states = {row["name"]: row["state"] for row in fleet}
        self.assertEqual((states[orchestrator], states[rescuer]), ("shell", "shell"))
        level, alert = system_status.fleet_health_alerts(fleet)[0]
        self.assertEqual(level, "crit")
        self.assertIn("Harbor orchestrator down (bare shell)", alert)


class FleetAlertTests(unittest.TestCase):
    def test_finished_orchestrator_alerts_down_naming_business_and_role(self):
        alerts = system_status.fleet_health_alerts([ORCH_FINISHED])
        self.assertEqual(alerts, [("crit", "Harbor orchestrator down (finished)")])
        self.assertEqual([r["text"] for r in system_status.standing_roles_down([ORCH_FINISHED])],
                         ["Harbor orchestrator down (finished)"])

    def test_finished_lane_and_live_orchestrator_stay_quiet(self):
        self.assertEqual(system_status.fleet_health_alerts([ORCH_LIVE, LANE_FINISHED]), [])
        self.assertEqual(system_status.standing_roles_down([ORCH_LIVE, LANE_FINISHED]), [])

    def test_configured_rescuer_down_alerts_once_and_leaves_the_shell_count(self):
        fleet = [ORCH_LIVE, role("harbor-rescuer", "shell", app="bash"), role("harbor-seo", "shell", app="bash")]
        # Single-user: this host's hc serves Harbor too, so its harbor-rescuer terminal is Harbor's.
        with mock.patch.object(system_status, "_RT_CFG", {"single_user": True, "rescuers": ["harbor-rescuer"]}), \
             mock.patch.object(system_status, "_WORKSPACES_BY_ID",
                               {"harbor": {"id": "harbor", "orchestrator": "harbor-orchestrator"}}):
            alerts = system_status.fleet_health_alerts(fleet)
        self.assertEqual(alerts, [("warn", "Harbor Rescuer down (bare shell)"), ("warn", "Harbor: 1 role at bare shell")])

    def test_another_business_row_named_like_a_local_rescuer_is_not_a_rescuer(self):
        # Security r3: a healthy local standby, a healthy Harbor orchestrator and a finished Harbor task named
        # standby raised "Harbor Standby down (finished)".
        with mock.patch.object(system_status, "_RT_CFG", MULTI):
            quiet = [STANDBY_LIVE, ORCH_LIVE, HARBOR_STANDBY_TASK]
            self.assertEqual(system_status.standing_roles_down(quiet), [])
            self.assertEqual(system_status.fleet_health_alerts(quiet), [])
            # Controls: a down local rescuer and a down remote orchestrator still alert; the namesake still does not.
            self.assertEqual(system_status.fleet_health_alerts([STANDBY_DOWN, ORCH_LIVE, HARBOR_STANDBY_TASK]),
                             [("warn", "Ops Standby down (finished)")])
            self.assertEqual(system_status.fleet_health_alerts([STANDBY_LIVE, ORCH_FINISHED, HARBOR_STANDBY_TASK]),
                             [("crit", "Harbor orchestrator down (finished)")])

    def test_a_remote_row_named_like_a_rescuer_gets_no_gate_probe_priority(self):
        lists = {"harbor": ["harbor-orchestrator", "standby", "harbor-seo"], "quarry": ["quarry-orchestrator"]}
        with mock.patch.object(system_status, "_RT_CFG", MULTI), \
             mock.patch.object(system_status, "GATE_WORKSPACES", ("harbor", "quarry")), \
             mock.patch.object(system_status, "_PULSE_TEAMS", set()), \
             mock.patch.object(system_status, "_gate_list_roles", side_effect=lambda _b, biz, _e, _d: lists[biz]):
            targets = system_status._gate_fleet_targets("/opt/gate-prompt", {})
            self.assertEqual(targets[:2], [("harbor", "harbor-orchestrator"), ("quarry", "quarry-orchestrator")])
            self.assertEqual(system_status._hc_probe_priority("standby"), (0, "standby"))

    def test_custom_orchestrator_is_down_and_a_prefixed_task_is_not(self):
        live_lead = role("duty-lead", "idle", owner="ops", app="claude")
        with mock.patch.object(system_status, "_WORKSPACES_BY_ID", DUTY_LEAD):
            self.assertEqual([r["text"] for r in system_status.standing_roles_down([role("duty-lead", "finished", owner="ops")])],
                             ["Ops orchestrator down (finished)"])
            self.assertEqual(system_status.standing_roles_down([live_lead, RUNNER_FINISHED]), [])
            self.assertEqual(system_status.fleet_health_alerts([live_lead, RUNNER_FINISHED]), [])
            missing = collect(json.dumps({"terminals": []}), workspaces=DUTY_LEAD)
            self.assertEqual([r["text"] for r in system_status.standing_roles_down(missing)],
                             ["Ops orchestrator down (offline)"])

    def test_an_idle_leftover_named_like_the_orchestrator_never_masks_the_configured_one(self):
        # Security r2 (1): duty-lead is configured and finished; an idle ops-orchestrator terminal is still listed
        # and format_role_display gives it role_kind orchestrator from its name alone.
        leftover = role("ops-orchestrator", "idle", owner="ops", kind="orchestrator", app="claude")
        with mock.patch.object(system_status, "_WORKSPACES_BY_ID", DUTY_LEAD):
            for fleet in ([role("duty-lead", "finished", owner="ops"), leftover],
                          [leftover, role("duty-lead", "finished", owner="ops")]):
                self.assertEqual([r["text"] for r in system_status.standing_roles_down(fleet)],
                                 ["Ops orchestrator down (finished)"])
                self.assertEqual(system_status.fleet_health_alerts(fleet), [("crit", "Ops orchestrator down (finished)")])
            self.assertEqual(system_status.standing_roles_down(
                [role("duty-lead", "idle", owner="ops", app="claude"), role("ops-orchestrator", "finished", owner="ops",
                                                                            kind="orchestrator")]), [])

    def test_configured_roles_are_probed_before_orchestrator_prefixed_lanes_spend_the_budget(self):
        # Security r2 (2): twelve ops-orchestrator-lane-* terminals and the orchestrator are listed ahead of a
        # configured standby that the detail stub reports finished.
        names = ["ops-orchestrator"] + [f"ops-orchestrator-lane-{i:02d}" for i in range(12)] + ["standby"]
        terms = [{"name": n, "address": f"t{i + 1}", "agent": "claude"} for i, n in enumerate(names)]
        details = {t["address"]: {"address": t["address"], "name": t["name"], "state": "live",
                                  "foreground": {"name": "claude", "argv": ["claude"]},
                                  "status": {"app": "claude", "state": "idle"}} for t in terms}
        details["t14"] = {"address": "t14", "name": "standby", "state": "finished"}
        self.assertGreater(len(names), system_status.HC_GET_MAX)
        fleet = collect(json.dumps({"terminals": terms}), details, rescuers=["standby"])
        states = {a["name"]: a["state"] for a in fleet}
        self.assertEqual((states["ops-orchestrator"], states["standby"]), ("idle", "offline"))
        self.assertEqual(sum(s == "unknown" for s in states.values()), len(names) - system_status.HC_GET_MAX)
        with mock.patch.object(system_status, "_RT_CFG", {"rescuers": ["standby"]}):
            self.assertEqual([r["text"] for r in system_status.standing_roles_down(fleet)], ["Ops Standby down (offline)"])

    def test_missing_local_orchestrator_is_offline_when_hc_lists_everything(self):
        listing = json.dumps({"terminals": [{"name": "ops-rescuer", "agent": "claude"}]})
        with mock.patch.object(system_status, "_resolve_hc_rows", return_value=[]):
            fleet = collect(listing, rescuers=["ops-rescuer"])
        self.assertEqual([(a["name"], a["owner"], a["state"]) for a in fleet], [("ops-orchestrator", "ops", "offline")])

    def test_an_unproven_listing_infers_no_absence(self):
        for listing in ("{}", json.dumps({"terminals": None}), json.dumps({"terminals": [{"agent": "claude"}]}),
                        json.dumps({"terminals": ["ops-orchestrator"]})):
            with self.subTest(listing=listing):
                self.assertEqual(collect(listing, rescuers=["standby"]), [])

    def test_a_listed_bash_rescuer_is_probed_and_down(self):
        listing = json.dumps({"terminals": [{"name": "ops-orchestrator", "address": "t1", "agent": "claude"},
                                            {"name": "standby", "address": "t2", "agent": "bash"}]})
        details = {"t1": {"address": "t1", "name": "ops-orchestrator", "state": "live",
                             "foreground": {"name": "claude", "argv": ["claude"]}, "status": {"app": "claude", "state": "idle"}},
                   "t2": {"address": "t2", "name": "standby", "state": "live",
                             "foreground": {"name": "bash", "argv": ["bash"]}, "status": {}}}
        fleet = collect(listing, details, rescuers=["standby"])
        self.assertEqual({a["name"]: a["state"] for a in fleet}, {"ops-orchestrator": "idle", "standby": "shell"})
        with mock.patch.object(system_status, "_RT_CFG", {"rescuers": ["standby"]}):
            self.assertEqual([r["text"] for r in system_status.standing_roles_down(fleet)], ["Ops Standby down (bare shell)"])


class DownGuardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "desk.db"
        env = mock.patch.dict(os.environ, {"STEER_STATE_DIR": tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.daemon = desk_d.DeskDaemon(self.db)
        self.addCleanup(self.daemon.close)
        push = mock.patch.object(steer_cli, "push_new_local_card", return_value={})
        self.push = push.start()
        self.addCleanup(push.stop)

    def sample(self, fleet, offset, config=CONFIG):
        return steer_guards.check_roles_down(config, db_path=self.db, now=NOW + offset, fleet=fleet)

    def card(self, key=DOWN_KEY):
        row = self.daemon.conn.execute("SELECT context, alert_meta_json FROM items WHERE alert_key=?", (key,)).fetchone()
        return row and (row[0], json.loads(row[1])["severity"])

    def front(self, key=DOWN_KEY):
        return tuple(self.daemon.conn.execute("SELECT subject, body FROM items WHERE alert_key=?", (key,)).fetchone())

    def test_a_name_too_long_for_a_headline_falls_back_to_the_role(self):
        name = "harbor-" + "x" * 120
        with mock.patch.object(system_status, "_WORKSPACES_BY_ID", {"harbor": {"id": "harbor", "orchestrator": name}}):
            self.go_down([role(name, "finished", kind="orchestrator")])
        self.assertEqual(self.front(steer_guards.role_down_key("harbor", name))[0],
                         "Harbor orchestrator has stopped and needs you")

    def go_down(self, fleet=(ORCH_FINISHED, LANE_FINISHED), start=0):
        for offset in range(start, start + 360, 60):
            self.sample(list(fleet), offset)

    def test_finished_orchestrator_alerts_after_the_threshold_once_and_resolves_when_live(self):
        for offset in range(0, 300, 60):
            self.sample([ORCH_FINISHED, LANE_FINISHED], offset)
        self.assertIsNone(self.card())
        for offset in (300, 360, 420):
            self.sample([ORCH_FINISHED, LANE_FINISHED], offset)
        details, severity = self.card()
        self.assertIn("Harbor orchestrator down (finished)", details)
        self.assertEqual((severity, self.push.call_count), ("watch", 1))
        self.assertEqual(self.front(), ("harbor-orchestrator has stopped and needs you",
                                        "harbor-orchestrator is not running, so its messages and work are waiting. Steer "
                                        "does not restart agents by itself. Please start it again in Herdr, or retire the "
                                        "workspace if you no longer need it."))
        self.sample([ORCH_LIVE], 480)
        self.assertEqual(self.card()[1], "resolved")

    def test_remote_running_shell_still_starts_a_down_card(self):
        # slim_terminal reports bash/running for both a live bash -il and a live bash -lc pytest.
        orch = {"name": "harbor-orchestrator", "pane_id": "t1", "agent": "bash", "agent_status": "running"}
        lane = {**orch, "name": "harbor-f120", "pane_id": "t2"}
        runner = {**orch, "name": "fix-2468-dashboard-tests", "pane_id": "t3"}
        namesake = {**orch, "name": "standby", "pane_id": "t4"}
        agents = {row["name"]: row for row in (orch, lane, runner, namesake)}

        def gate(argv, **_kw):
            result = ({"type": "agent_list", "agents": list(agents.values())} if argv[2] == "--list"
                      else {"type": "agent_info", "agent": agents[argv[3]]})
            return subprocess.CompletedProcess(argv, 0, json.dumps({"result": result}), "")

        with mock.patch.object(system_status, "_RT_CFG", MULTI), \
             mock.patch.object(system_status, "LOCAL_OWNER", "ops"), \
             mock.patch.object(system_status, "_WORKSPACES_BY_ID", {"harbor": {"id": "harbor", "orchestrator": orch["name"]}}), \
             mock.patch.object(system_status, "GATE_WORKSPACES", ("harbor",)):
            with mock.patch.object(system_status.shutil, "which", return_value=None), \
                 mock.patch.object(system_status.Path, "is_file", lambda path: path.name == "gate-prompt"), \
                 mock.patch.object(system_status.subprocess, "run", side_effect=gate):
                fleet = system_status.collect_fleet()
            self.assertEqual({row["name"]: row["state"] for row in fleet}, {
                orch["name"]: "shell", lane["name"]: "unknown", runner["name"]: "unknown", namesake["name"]: "unknown",
            })
            self.assertEqual(system_status.fleet_health_alerts([row for row in fleet if row["name"] != orch["name"]]), [])
            alerts = system_status.fleet_health_alerts(fleet)
            self.assertEqual([level for level, _ in alerts], ["crit"])
            self.assertIn("Harbor orchestrator down (bare shell)", alerts[0][1])
            self.go_down(fleet)
        details, severity = self.card()
        self.assertIn("Harbor orchestrator down (bare shell)", details)
        self.assertEqual((severity, self.push.call_count), ("watch", 1))

    def test_only_a_recognized_live_state_of_the_same_business_and_role_resolves(self):
        self.go_down()
        namesake = role("harbor-orchestrator", "idle", owner="quarry", kind="orchestrator", app="claude")
        offset = 360
        for fleet in ([role("harbor-orchestrator", "unknown", kind="orchestrator")],
                      [role("harbor-orchestrator", "indeterminate", kind="orchestrator")],
                      [], [namesake], [role("harbor-orchestrator", "", kind="orchestrator", app="claude")]):
            with self.subTest(fleet=fleet):
                self.sample(fleet, offset)
                self.assertEqual(self.card()[1], "watch")
            offset += 60
        self.sample([ORCH_LIVE], offset)
        self.assertEqual((self.card()[1], self.push.call_count), ("resolved", 1))

    def test_one_watch_card_and_one_push_with_no_timed_escalation(self):
        for offset in range(0, 4 * 3600, 60):
            self.sample([ORCH_FINISHED], offset)
        self.assertEqual((self.card()[1], self.push.call_count), ("watch", 1))
        self.assertEqual(self.daemon.conn.execute("SELECT COUNT(*) FROM items WHERE alert_key IS NOT NULL").fetchone()[0], 1)

    def test_another_business_row_named_like_a_local_rescuer_never_cards(self):
        # Security r3: six samples used to open agent:harbor:standby:down with one push.
        def count(prefix):
            return self.daemon.conn.execute("SELECT COUNT(*) FROM items WHERE alert_key LIKE ?",
                                            (prefix + "%",)).fetchone()[0]
        with mock.patch.object(system_status, "_RT_CFG", MULTI):
            self.go_down([STANDBY_LIVE, ORCH_LIVE, HARBOR_STANDBY_TASK])
            self.assertEqual((count("agent:"), self.push.call_count), (0, 0))
            self.go_down([STANDBY_DOWN, ORCH_LIVE, HARBOR_STANDBY_TASK], start=360)
            self.assertIn("Ops Standby down (finished)", self.card("agent:ops:standby:down")[0])
            self.go_down([STANDBY_DOWN, ORCH_FINISHED, HARBOR_STANDBY_TASK], start=720)
            self.assertIn("Harbor orchestrator down (finished)", self.card()[0])
        self.assertEqual((count("agent:harbor:standby:"), count("agent:"), self.push.call_count), (0, 2, 2))

    def test_custom_orchestrator_cards_and_a_prefixed_finished_task_does_not(self):
        with mock.patch.object(system_status, "_WORKSPACES_BY_ID", DUTY_LEAD):
            self.go_down([role("duty-lead", "finished", owner="ops"), RUNNER_FINISHED])
        self.assertIn("Ops orchestrator down (finished)", self.card("agent:ops:duty-lead:down")[0])
        self.assertEqual(self.daemon.conn.execute("SELECT COUNT(*) FROM items WHERE alert_key IS NOT NULL").fetchone()[0], 1)

    def test_an_idle_leftover_named_like_the_orchestrator_never_masks_the_configured_one(self):
        leftover = role("ops-orchestrator", "idle", owner="ops", kind="orchestrator", app="claude")
        with mock.patch.object(system_status, "_WORKSPACES_BY_ID", DUTY_LEAD):
            self.go_down([role("duty-lead", "finished", owner="ops"), leftover])
        self.assertIn("Ops orchestrator down (finished)", self.card("agent:ops:duty-lead:down")[0])
        self.assertEqual(self.push.call_count, 1)

    def test_the_longest_workspace_and_role_open_recover_and_retire_on_a_key_that_fits(self):
        # Security r2 (3): a 24-character workspace and a 64-character role used to need a 100-character key, and
        # the guard skipped the card without a word.
        import sqlite3
        import workspace_retire
        key = steer_guards.role_down_key(LONG_WS, LONG_ROLE)
        self.assertLessEqual(len(key), 96)
        self.assertTrue(desk_d.ALERT_KEY_RE.fullmatch(key))
        self.assertEqual(key, steer_guards.role_down_key(LONG_WS, LONG_ROLE))
        self.assertNotEqual(key, steer_guards.role_down_key(LONG_WS, LONG_ROLE[:-1] + "b"))
        self.assertEqual(workspace_retire._DOWN_KEY_RE.fullmatch(key).group(1), LONG_WS)
        down = [role(LONG_ROLE, "finished", owner=LONG_WS)]
        live = [role(LONG_ROLE, "idle", owner=LONG_WS, app="claude")]
        with mock.patch.object(system_status, "_WORKSPACES_BY_ID", {LONG_WS: {"id": LONG_WS, "orchestrator": LONG_ROLE}}):
            for offset in range(0, 360, 60):
                self.sample(down, offset, LONG_CONFIG)
            self.assertIn("orchestrator down (finished)", self.card(key)[0])
            self.assertEqual((self.card(key)[1], self.push.call_count), ("watch", 1))
            self.sample(live, 360, LONG_CONFIG)
            self.assertEqual(self.card(key)[1], "resolved")
            for offset in range(420, 780, 60):
                self.sample(down, offset, LONG_CONFIG)
            self.assertEqual((self.card(key)[1], self.push.call_count), ("watch", 2))
            conn = sqlite3.connect(self.db)
            conn.row_factory = sqlite3.Row
            try:
                found = workspace_retire._live_alerts(conn, LONG_WS, steer_cli.LOCAL_OWNER, [LONG_WS])
            finally:
                conn.close()
            self.assertEqual([r["alert_key"] for r in found], [key])
            self.sample(down, 780, CONFIG)
            self.assertEqual(self.card(key)[1], "resolved")

    def test_a_closed_card_or_a_removed_business_is_forgotten_so_a_later_outage_cards_afresh(self):
        self.go_down()
        self.daemon.upsert_alert_item(owner=steer_cli.LOCAL_OWNER, alert_key=DOWN_KEY, subject="Agent down",
                                      body="Closed.", alert_meta={"alert_key": DOWN_KEY, "severity": "resolved"})
        self.go_down(start=360)
        self.assertEqual((self.card()[1], self.push.call_count), ("watch", 2))
        without = {**CONFIG, "workspaces": [w for w in CONFIG["workspaces"] if w["id"] != "harbor"]}
        self.sample([ORCH_FINISHED], 720, without)
        self.assertEqual(self.card()[1], "resolved")
        self.assertNotIn(DOWN_KEY, json.loads(self.daemon.conn.execute(
            "SELECT value FROM meta WHERE key='agent_down'").fetchone()[0])["roles"])

    def test_finished_lane_and_live_orchestrator_never_card(self):
        for offset in range(0, 900, 60):
            self.sample([ORCH_LIVE, LANE_FINISHED], offset)
        self.assertEqual(self.daemon.conn.execute("SELECT COUNT(*) FROM items WHERE alert_key IS NOT NULL").fetchone()[0], 0)
        self.push.assert_not_called()

    def test_a_sampling_gap_restarts_the_timer(self):
        self.sample([ORCH_FINISHED], 0)
        self.sample([ORCH_FINISHED], 600)
        self.assertIsNone(self.card())

    def test_non_shell_running_task_lanes_count_as_working_in_pulse_and_working_fleet(self):
        quiet_orch = role("harbor-orchestrator", "done", kind="orchestrator", app="claude")
        running_lane = {"name": "harbor-site-build", "display_label": "Site Build", "role_kind": "task",
                        "owner": "harbor", "team_label": "Harbor", "state": "running", "app": ""}
        bare_shell = {"name": "harbor-shell", "display_label": "Shell", "role_kind": "task",
                      "owner": "harbor", "team_label": "Harbor", "state": "running", "app": "bash"}
        fleet = [quiet_orch, running_lane, bare_shell]
        self.assertEqual([a["name"] for a in system_status.working_fleet(fleet)], ["harbor-site-build"])
        with mock.patch.object(system_status, "_FLEET_TEAMS", ("harbor",)), \
             mock.patch.object(system_status, "_WORKSPACES_BY_ID",
                               {"harbor": {"id": "harbor", "orchestrator": "harbor-orchestrator"}}), \
             mock.patch.object(system_status, "LOCAL_OWNER", "ops"):
            pulse = system_status.collect_business_pulse(fleet, [], None, now_ts=1_765_000_000.0)
        self.assertEqual(len(pulse), 1)
        self.assertEqual(pulse[0]["status"], "working")
        self.assertEqual(pulse[0]["active_count"], 1)
        self.assertEqual(pulse[0]["roster_count"], 3)


if __name__ == "__main__":
    unittest.main()
