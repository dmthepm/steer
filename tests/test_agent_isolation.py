"""Steer tests must never wake an operator's terminals, even on an installed host."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import desk_d
import preset_runner
import steer_cli
import steer_paths
import steer_presets
import user_playbooks


class AgentIsolationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in ("hc", "custom-launcher", "gate-prompt", "prompt-platform"):
            binary = self.root / name
            binary.write_text('#!/bin/sh\necho called > "$0".called\nexit 1\n')
            binary.chmod(0o700)
        env = mock.patch.dict(os.environ, {"PATH": str(self.root), "HOME": str(self.root)}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.assert_no_exec)

    def assert_no_exec(self):
        self.assertEqual(list(self.root.glob("*.called")), [])

    def test_local_delivery_and_both_playbook_wakes_never_execute_hc(self):
        self.assertTrue(steer_paths.ISOLATE_AGENTS)
        owner = desk_d.LOCAL_OWNER
        target = "fixture-worker"
        cfg = {"local_owner": owner, "workspaces": [{"id": owner, "orchestrator": target}]}
        for binary in (None, str(self.root / "custom-launcher")):
            transport = desk_d.HCTransport(single_user=True, hc_bin=binary)
            self.assertEqual(transport.deliver(owner, target, "test")[0], "error")
            self.assertEqual(transport._hc_connect_send("t1", "test", if_idle=True, env={})[0], "error")
        self.assertEqual(preset_runner.wake(steer_presets.SPECS_BY_ID["evenings-back"], cfg), "error")
        self.assertEqual(user_playbooks.wake({"workspace": owner, "id": "sample"}, self.root, cfg), "error")

    def test_business_gate_socket_files_and_notifications_are_inert(self):
        transport = desk_d.HCTransport(single_user=False, use_gate_socket=True)
        with mock.patch.object(desk_d.socket, "socket") as socket:
            self.assertEqual(transport.deliver("other", "fixture-worker", "test")[0], "error")
            reply = desk_d._call_platform_socket({"platform_socket": "fixture", "agent_uid": 1}, "agent.prompt", {})
            self.assertIn("error", reply)
            socket.assert_not_called()
        receipt, = desk_d.send_attachments_to_business("other", "fixture-worker", [{"path": "example"}])
        self.assertFalse(receipt["notified_ok"])
        with self.assertRaises(OSError):
            steer_cli.send_via_business_gate({}, gate_cmd=str(self.root / "custom-launcher"))

    def test_absolute_and_path_probes_are_blocked_even_with_replaced_environment(self):
        for command in ("hc", str(self.root / "hc"), "gate-prompt", "prompt-platform"):
            with self.subTest(command=command), self.assertRaises(PermissionError):
                subprocess.run([command, "ls"], check=False)

    def test_child_interpreters_cannot_wake_agents(self):
        probe = """
import sys
sys.path.insert(0, sys.argv[1])
import desk_d
transport = desk_d.HCTransport(single_user=True, hc_bin=sys.argv[2])
assert transport.deliver(desk_d.LOCAL_OWNER, 'fixture-worker', 'test')[0] == 'error'
"""
        for flag in ("STEER_TEST_ISOLATION", "NODE_TEST_CONTEXT"):
            with self.subTest(flag=flag):
                subprocess.run([sys.executable, "-I", "-c", probe, ROOT, self.root / "custom-launcher"],
                               env={**os.environ, flag: "1"}, check=True, timeout=15)
