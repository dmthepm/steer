"""HS655: setup recommends alerts plus one idle recovery agent, set with `steer init --rescuer`."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import release_flow
import steer_cli
import steer_setup


class RescuerSetupTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        root = Path(self.td.name)
        self.env = steer_setup.Env(paths=steer_setup.Paths.default(home=root, state_dir=root / "state"))
        self.config = self.env.paths.config

    def tearDown(self):
        self.td.cleanup()

    def init(self, *argv):
        return steer_setup.run_init(steer_cli.build_parser().parse_args(["init", *argv]), self.env)

    def test_rescuer_flag_sets_only_runtime_rescuers_and_points_at_the_preset(self):
        self.init("--workspace", "ops:Ops:ops-orchestrator")
        raw = json.loads(self.config.read_text())
        raw["runtime"]["agent_blocked_seconds"] = 600
        raw["owner_name"] = "Sam"
        self.config.write_text(json.dumps(raw))
        res = self.init("--rescuer", "ops-recovery", "--rescuer", "ops-fallback")
        after = json.loads(self.config.read_text())
        self.assertEqual(after["runtime"]["rescuers"], ["ops-recovery", "ops-fallback"])
        self.assertEqual(after["runtime"]["agent_blocked_seconds"], 600)
        self.assertEqual(after["owner_name"], "Sam")
        self.assertEqual(after["runtime"]["single_user"], True)
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        step = next(s for s in res["steps"] if s["id"] == "recovery")
        self.assertEqual(step["action"], "updated")
        self.assertTrue(any("Blocked agents" in n and "restart" in n for n in res["next"]))
        again = self.init("--rescuer", "ops-recovery", "--rescuer", "ops-fallback")
        self.assertEqual(next(s for s in again["steps"] if s["id"] == "recovery")["action"], "kept")

    def test_rescuer_flag_refuses_hc_addresses_and_duplicates_without_writing(self):
        self.init()
        before = self.config.read_bytes()
        for names in (["t1bb"], ["ops-recovery", "ops-recovery"], ["bad name"]):
            with self.subTest(names=names), self.assertRaises(steer_setup.SetupError):
                self.init(*sum((["--rescuer", n] for n in names), []))
        self.assertEqual(self.config.read_bytes(), before)

    def test_fresh_init_with_rescuer_writes_it(self):
        self.init("--rescuer", "ops-recovery")
        self.assertEqual(json.loads(self.config.read_text())["runtime"]["rescuers"], ["ops-recovery"])

    def test_doctor_core_warns_without_a_rescuer_and_passes_with_one(self):
        self.init()
        row = next(c for c in steer_setup.phase_core(self.env) if c["id"] == "agents.recovery")
        self.assertEqual(row["status"], "warn")
        self.assertIn("steer init --rescuer", row["fix"])
        self.init("--rescuer", "ops-recovery")
        with mock.patch("steer_guards.rescuer_health", return_value="1 configured, 1 healthy."):
            row = next(c for c in steer_setup.phase_core(self.env) if c["id"] == "agents.recovery")
        self.assertEqual((row["status"], row["detail"]), ("pass", "1 configured, 1 healthy."))

    def test_post_update_review_recommends_a_recovery_agent(self):
        self.assertIn("alerts plus one idle recovery agent", release_flow.WELCOME_PROMPT)
        self.assertIn("steer init --rescuer", release_flow.WELCOME_PROMPT)

    def test_setup_skill_recommends_alerts_plus_recovery_agent(self):
        root = Path(__file__).resolve().parents[1] / "skills"
        skill = (root / "steer-setup" / "SKILL.md").read_text()
        self.assertIn("A) alerts plus one idle recovery agent *(recommended)*, B) alerts only, or C) off", skill)
        for rel in ("steer-setup/SKILL.md", "steer-setup/references/day-2.md", "steer-workspaces/SKILL.md"):
            text = (root / rel).read_text()
            self.assertIn("steer init --rescuer", text, rel)
            self.assertNotIn("edit the private Steer config and set `runtime.rescuers`", text, rel)


if __name__ == "__main__":
    unittest.main()
