"""Agent rows on Fleet name the model that runs: a Codex that hides its executable, and a role behind the gate."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "tests")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import hc_transport
import steer_config
import system_status
from test_hc_transport import HiddenCodex


class HiddenCodexFleetTests(unittest.TestCase):
    """hc names no foreground for a Codex that sets PR_SET_DUMPABLE=0. Fleet accepts it only on delivery's proof."""

    def setUp(self):
        self.codex = HiddenCodex(self)
        roots = mock.patch.object(hc_transport, "DEFAULT_LOCAL_AGENT_EXE_PREFIXES", {"codex": (self.codex.install,)})
        roots.start()
        self.addCleanup(roots.stop)
        self.argv = ["/usr/bin/env", "-u", "OPENAI_API_KEY", str(self.codex.exe), "-m", "gpt-6.2-sol",
                     "--config", "model_reasoning_effort=low"]

    def fleet_row(self, *, single_user=False, **fields):
        term = self.codex.term(**{"argv": self.argv, **fields})
        rows = [{"name": self.codex.name, "term": {"address": term["address"], "name": self.codex.name}}]
        proc = subprocess.CompletedProcess(["hc"], 0, stdout=json.dumps(term), stderr="")
        with mock.patch.dict(system_status._RT_CFG, {"single_user": single_user}), \
                mock.patch.object(system_status.subprocess, "run", return_value=proc):
            row = system_status._resolve_hc_rows("hc", rows, {})[0]
        return row["state"], row["app"], row["model"]

    def test_a_proven_codex_reports_its_state_and_launch_model(self):
        for single_user in (False, True):
            for state in ("idle", "working", "done", "blocked"):
                with self.subTest(single_user=single_user, state=state):
                    self.assertEqual(self.fleet_row(single_user=single_user, state=state), (state, "codex", "gpt-6.2-sol"))

    def test_a_process_that_does_not_prove_itself_stays_unknown(self):
        other = os.getuid() + 1
        for label, facts in (("another user", dict(uids=(other,) * 4)), ("setuid", dict(uids=(os.getuid(), 0, 0, 0))),
                             ("foreground shell", dict(tpgid=5151)), ("wrong comm", dict(comm="bash")),
                             ("wrong argv0", dict(argv0="/bin/bash"))):
            for single_user in (False, True):
                with self.subTest(case=label, single_user=single_user):
                    self.codex.process(**facts)
                    self.assertEqual(self.fleet_row(single_user=single_user)[:2], ("unknown", ""))
        self.codex.process()
        self.codex.exe_links["4242"] = str(self.codex.exe)
        self.assertEqual(self.fleet_row()[:2], ("unknown", ""), "a readable executable is not hidden")

    def test_a_multi_user_install_needs_the_launch_argv_to_name_the_running_program(self):
        other = str(self.codex.program(self.codex.install / "0.170.0/bin/codex"))
        for argv in ([other, "-m", "gpt-6.2-sol"], ["codex", "-m", "gpt-6.2-sol"], []):
            with self.subTest(argv=argv):
                self.assertEqual(self.fleet_row(argv=argv)[:2], ("unknown", ""))

    def test_the_proof_is_only_for_codex_with_no_foreground_and_a_live_status(self):
        proof = mock.patch.object(hc_transport, "_hidden_codex_proc", side_effect=AssertionError("proof used"))
        with proof:
            for fields in ({"status": {"app": "claude-code", "state": "done"}}, {"status": {"app": "antigravity", "state": "done"}},
                           {"status": {"app": "codex", "state": "starting"}}, {"status": None},
                           {"foreground": {"name": "", "pid": 4242}}, {"foreground": {"name": "vim", "pid": 4242}},
                           {"pid": None}, {"pid": 1}):
                with self.subTest(fields=fields):
                    self.assertEqual(self.fleet_row(**fields)[:2], ("unknown", ""))
            with mock.patch.object(hc_transport, "PROC_BACKEND", "libproc"):
                self.assertEqual(self.fleet_row()[:2], ("unknown", ""))


class LaunchEnvTests(unittest.TestCase):
    """A role launched through env names its model as well as a bare launch does."""

    def test_model_is_read_past_a_leading_env(self):
        codex = ["codex", "-m", "gpt-6.2-sol"]
        for argv in (codex, ["env", *codex], ["/usr/bin/env", "-i", "-u", "A", "--", "B=c", *codex],
                     ["env", "A=b", "bash", "-lc", "exec codex -m gpt-6.2-sol"], ["bash", "-c", "env A=b codex -m gpt-6.2-sol"]):
            with self.subTest(argv=argv):
                self.assertEqual(steer_config.hc_model_identity({"argv": argv}), ("codex", "gpt-6.2-sol"))
        for argv in (["env", "-S", "codex -m gpt-6.2-sol"], ["env", "-u"], ["env"], ["env", "A=b"], ["env", 7], "codex", None):
            with self.subTest(argv=argv):
                self.assertEqual(steer_config.hc_model_identity({"argv": argv}), ("", ""))


class GateModelTests(unittest.TestCase):
    def role(self, **agent):
        answer = {"result": {"agent": {"name": "product-builder", "agent_status": "working", **agent}}}
        proc = subprocess.CompletedProcess(["gate-prompt"], 0, stdout=json.dumps(answer), stderr="")
        with mock.patch.object(system_status.subprocess, "run", return_value=proc):
            return system_status._gate_probe_role("gate-prompt", ("product", "product-builder"), {})

    def test_the_gate_model_reaches_the_fleet_row(self):
        for agent, model in (("claude", "claude-opus-5-6"), ("codex", "gpt-6.2-sol"), ("codex", "gpt-6.3-astra"),
                             ("antigravity", "gemini-4-neon-high")):
            with self.subTest(model=model):
                row = self.role(agent=agent, model=model)
                self.assertEqual((row["app"], row["state"], row["model"]), (agent, "working", model))

    def test_a_missing_or_unsafe_gate_model_is_blank(self):
        for fields in ({}, {"model": ""}, {"model": None}, {"model": 7}, {"model": ["x"]}, {"model": "/srv/models/x"},
                       {"model": "<b>opus</b>"}, {"model": "token=abc"}):
            with self.subTest(fields=fields):
                self.assertEqual(self.role(agent="claude", **fields)["model"], "")


if __name__ == "__main__":
    unittest.main()
