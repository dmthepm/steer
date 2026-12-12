#!/usr/bin/env python3
"""steer_paths.state_dir(): STEER_STATE_DIR moves every Steer state file; the default stays ~/.local/state/desk."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import steer_paths


class StateDirTests(unittest.TestCase):
    def test_default_is_home_local_state_desk(self) -> None:
        expected = Path.home() / ".local" / "state" / "desk"
        self.assertEqual(steer_paths.state_dir({}), expected)
        self.assertEqual(steer_paths.default_state_dir(), expected)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("STEER_STATE_DIR", None)
            self.assertEqual(steer_paths.state_dir(), expected)

    def test_blank_override_keeps_default(self) -> None:
        self.assertEqual(steer_paths.state_dir({"STEER_STATE_DIR": "   "}), steer_paths.default_state_dir())
        self.assertEqual(steer_paths.state_dir({"STEER_STATE_DIR": ""}), steer_paths.default_state_dir())

    def test_override_is_honoured_and_tilde_expanded(self) -> None:
        self.assertEqual(steer_paths.state_dir({"STEER_STATE_DIR": "/srv/steer-state"}), Path("/srv/steer-state"))
        self.assertEqual(steer_paths.state_dir({"STEER_STATE_DIR": "~/steer-alt"}), Path.home() / "steer-alt")
        with mock.patch.dict(os.environ, {"STEER_STATE_DIR": "/srv/from-environ"}):
            self.assertEqual(steer_paths.state_dir(), Path("/srv/from-environ"))

    def test_every_state_dir_caller_follows_the_override(self) -> None:
        """A fresh interpreter with STEER_STATE_DIR set resolves the DB, config, vapid, media and stash there."""
        with tempfile.TemporaryDirectory() as td:
            sd = Path(td) / "alt-state"
            probe = (
                "import sys, json; sys.path.insert(0, sys.argv[1]);"
                "import desk_d, steer_config, steer_cli, inbox_sync, reading_mix_fetch, watchdog_heartbeat, webpush;"
                "print(json.dumps([str(desk_d.DEFAULT_DB), str(steer_config.DEFAULT_USER_CONFIG_PATH),"
                " str(steer_cli.DEFAULT_OPERATOR_DB), str(inbox_sync.DEFAULT_MEDIA_DIR),"
                " str(inbox_sync.DEFAULT_WORKSPACE_PROJECTS_CACHE), str(reading_mix_fetch.DEFAULT_STATE_DIR),"
                " str(webpush.DEFAULT_VAPID_PATH),"
                " str(watchdog_heartbeat.load_config(need_secret=False)['token_file'])]))"
            )
            env = {"HOME": td, "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "STEER_STATE_DIR": str(sd),
                   "WATCHDOG_URL": "https://wd.example.workers.dev", "STEER_TEST_ISOLATION": "1"}
            proc = subprocess.run([sys.executable, "-I", "-c", probe, str(ROOT)], capture_output=True, text=True,
                                  timeout=60, env=env, cwd=td)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            import json

            paths = [Path(p) for p in json.loads(proc.stdout.strip().splitlines()[-1])]
            self.assertEqual(paths, [
                sd / "desk.db", sd / "steer.config.json", sd / "desk.db", sd / "media",
                sd / "workspace-projects.json", sd, sd / "vapid.json", sd / "token",
            ])

            env.pop("STEER_STATE_DIR")
            proc = subprocess.run([sys.executable, "-I", "-c", probe, str(ROOT)], capture_output=True, text=True,
                                  timeout=60, env=env, cwd=td)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            default = Path(td) / ".local" / "state" / "desk"
            paths = [Path(p) for p in json.loads(proc.stdout.strip().splitlines()[-1])]
            self.assertEqual(paths[0], default / "desk.db")
            self.assertTrue(all(p == default or default in p.parents for p in paths), paths)


if __name__ == "__main__":
    unittest.main()
