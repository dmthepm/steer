#!/usr/bin/env python3
"""One route rule for a workspace's agents, shared by delivery, fleet roles and Working-row metadata.

Single-user (every workspace's agents under one OS login): each workspace, primary or not, is reached through this
login's verified local hc, and no business gate is tried. Multi-user (one OS account per workspace): a non-local
workspace is reached only through its business gate and never silently collapses onto local hc.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import desk_d
import system_status

LOCAL = system_status.LOCAL_OWNER
SECOND = next(ws for ws in system_status._WORKSPACES_BY_ID if ws != LOCAL)
LOCAL_ORCH = system_status._WORKSPACES_BY_ID[LOCAL]["orchestrator"]
SECOND_ORCH = system_status._WORKSPACES_BY_ID[SECOND]["orchestrator"]
TARGETS = [(LOCAL, LOCAL_ORCH), (SECOND, SECOND_ORCH)]
WORKING_MS = 1796750000000  # 2026-12-08T17:13:20Z


class _Calls:
    """A fake subprocess.run for `hc ls --json` and `gate-prompt <owner> --get <name>`, recording each argv."""

    def __init__(self) -> None:
        self.argvs: list[list[str]] = []

    def run(self, argv, **_kw):
        self.argvs.append(list(argv))
        if argv[1:] == ["ls", "--json"]:
            terms = [{"address": f"t{i}", "name": name, "state": "live", "status": {"state": "working"}}
                     for i, (_owner, name) in enumerate(TARGETS, start=1)]
            return mock.Mock(returncode=0, stdout=json.dumps({"terminals": terms}))
        if "--get" in argv:
            agent = {"agent_status": "working", "status_ms": WORKING_MS, "labels": {}}
            return mock.Mock(returncode=0, stdout=json.dumps({"result": {"agent": agent}}))
        return mock.Mock(returncode=1, stdout="")

    def gate_gets(self) -> list[list[str]]:
        return [a[1:] for a in self.argvs if "--get" in a]

    def hc_lists(self) -> int:
        return sum(1 for a in self.argvs if a[1:] == ["ls", "--json"])


def _fake_fg(_hc_bin, addr, name, _env, *, timeout=None, timed_out_ev=None):
    return ("working", "claude", {"address": addr, "name": name, "state": "live", "status_ms": WORKING_MS, "labels": {}})


def _waiting_meta(single_user: bool):
    calls = _Calls()
    fg = mock.Mock(side_effect=_fake_fg)
    with mock.patch.dict(system_status._RT_CFG, {"single_user": single_user}), \
         mock.patch.dict(system_status._WAIT_META_CACHE, {"key": None, "at": 0.0, "data": {}}), \
         mock.patch.object(system_status.shutil, "which", return_value=sys.executable), \
         mock.patch.object(system_status.subprocess, "run", side_effect=calls.run), \
         mock.patch.object(system_status, "_hc_get_foreground", fg):
        meta = system_status.collect_verified_waiting_meta(list(TARGETS))
    return meta, calls, [c.args[2] for c in fg.call_args_list]


def _delivered_by(single_user: bool, owner: str, target: str) -> str:
    transport = desk_d.HCTransport(single_user=single_user)
    with mock.patch.object(transport, "_deliver_local_hc", return_value=("delivered", "local")) as local, \
         mock.patch.object(transport, "_deliver_business_gate", return_value=("delivered", "gate")) as gate:
        transport.deliver(owner, target, "hello")
    assert local.called != gate.called
    return "local" if local.called else "gate"


class SingleUserTwoWorkspacesTests(unittest.TestCase):
    """Two workspaces under one Linux login: both are local, and no business gate is tried for either."""

    def test_route_rule(self) -> None:
        self.assertTrue(desk_d.routes_to_local_hc(LOCAL, True))
        self.assertTrue(desk_d.routes_to_local_hc(SECOND, True))

    def test_delivery_uses_local_hc_for_both(self) -> None:
        self.assertEqual(_delivered_by(True, LOCAL, LOCAL_ORCH), "local")
        self.assertEqual(_delivered_by(True, SECOND, SECOND_ORCH), "local")

    def test_fleet_lists_both_orchestrators_as_local_roles(self) -> None:
        with mock.patch.dict(system_status._RT_CFG, {"single_user": True}):
            self.assertEqual(system_status._local_fleet_owner(SECOND_ORCH), SECOND)
            self.assertIn(SECOND_ORCH, system_status._local_standing_names())
            self.assertIn(LOCAL_ORCH, system_status._local_standing_names())

    def test_waiting_meta_probes_both_through_local_hc_and_never_the_gate(self) -> None:
        meta, calls, probed = _waiting_meta(single_user=True)
        self.assertEqual(calls.gate_gets(), [], "single-user must not try a business gate for any workspace")
        self.assertEqual(calls.hc_lists(), 1)
        self.assertEqual(sorted(probed), sorted([LOCAL_ORCH, SECOND_ORCH]))
        for pair in TARGETS:
            self.assertEqual(meta[pair]["agent_state"], "working", pair)
            self.assertEqual(meta[pair]["working_since"], "2026-12-08T17:13:20Z", pair)


class IsolatedAccountsTests(unittest.TestCase):
    """One OS account per workspace: the secondary workspace needs its gate and never falls back to local hc."""

    def test_route_rule(self) -> None:
        self.assertTrue(desk_d.routes_to_local_hc(LOCAL, False))
        self.assertFalse(desk_d.routes_to_local_hc(SECOND, False))

    def test_delivery_uses_the_gate_for_the_secondary_workspace_only(self) -> None:
        self.assertEqual(_delivered_by(False, LOCAL, LOCAL_ORCH), "local")
        self.assertEqual(_delivered_by(False, SECOND, SECOND_ORCH), "gate")

    def test_fleet_keeps_the_secondary_orchestrator_off_this_login(self) -> None:
        with mock.patch.dict(system_status._RT_CFG, {"single_user": False}):
            self.assertEqual(system_status._local_fleet_owner(SECOND_ORCH), LOCAL)
            self.assertNotIn(SECOND_ORCH, system_status._local_standing_names())

    def test_waiting_meta_asks_the_gate_for_the_secondary_workspace_and_never_local_hc(self) -> None:
        meta, calls, probed = _waiting_meta(single_user=False)
        self.assertEqual(calls.gate_gets(), [[SECOND, "--get", SECOND_ORCH]])
        self.assertEqual(probed, [LOCAL_ORCH], "the isolated workspace's terminal must never be probed on local hc")
        self.assertEqual(meta[(SECOND, SECOND_ORCH)]["agent_state"], "working")
        self.assertEqual(meta[(LOCAL, LOCAL_ORCH)]["agent_state"], "working")

    def test_without_a_gate_the_secondary_workspace_gets_no_metadata_rather_than_local(self) -> None:
        calls = _Calls()
        fg = mock.Mock(side_effect=_fake_fg)
        which = lambda name: sys.executable if name == "hc" else None  # noqa: E731
        with mock.patch.dict(system_status._RT_CFG, {"single_user": False}), \
             mock.patch.dict(system_status._WAIT_META_CACHE, {"key": None, "at": 0.0, "data": {}}), \
             mock.patch.object(system_status.shutil, "which", side_effect=which), \
             mock.patch.object(system_status.Path, "is_file", lambda p: str(p) == sys.executable), \
             mock.patch.object(system_status.subprocess, "run", side_effect=calls.run), \
             mock.patch.object(system_status, "_hc_get_foreground", fg):
            meta = system_status.collect_verified_waiting_meta(list(TARGETS))
        self.assertNotIn((SECOND, SECOND_ORCH), meta)
        self.assertEqual([c.args[2] for c in fg.call_args_list], [LOCAL_ORCH])


if __name__ == "__main__":
    unittest.main()
