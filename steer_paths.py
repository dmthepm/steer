#!/usr/bin/env python3
"""steer_paths.py: the one place that says where Steer keeps its local state (stdlib only).

The state dir holds desk.db, the deck token, steer.config.json, vapid.json, media and the reading stash.
Set STEER_STATE_DIR to move all of it at once; otherwise it stays at ~/.local/state/desk. The on-disk
"desk" name is a storage contract kept for existing installs, not product wording.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Mapping, Optional

STATE_DIR_ENV = "STEER_STATE_DIR"
DEFAULT_STATE_SUBDIR = Path(".local") / "state" / "desk"


def _running_python_suite() -> bool:
    """Recognize Steer's test modules under discovery and direct file runs."""
    if "unittest" not in sys.modules:
        return False
    tests = Path(__file__).resolve().parent / "tests"
    for name, module in tuple(sys.modules.items()):
        if name == "__main__" or name.rsplit(".", 1)[-1].startswith("test_"):
            filename = getattr(module, "__file__", None)
            if filename and Path(filename).resolve().parent == tests:
                return True
    return False


def _deny_agent_exec(event: str, args: tuple) -> None:
    # Include read-only probes and absolute fallbacks. Mock runners and fixture
    # programs with their own names still exercise the protocol normally.
    if event in ("subprocess.Popen", "os.posix_spawn", "os.exec") and not isinstance(args[0], int):
        executable = os.path.basename(os.fsdecode(args[0]))
        if executable in {"hc", "herdr-core", "hc-prompt", "agent-prompt", "gate-prompt", "prompt-platform"}:
            raise PermissionError("agent commands disabled in tests")


# The test process owns a private state directory. Its children may have their
# own fixture config, so only the parent discards the operator's configuration.
if _running_python_suite():
    import atexit
    import tempfile

    _test_home = tempfile.TemporaryDirectory(prefix="steer-tests-", dir=Path.home())
    atexit.register(_test_home.cleanup)
    os.environ["HOME"] = _test_home.name
    os.environ[STATE_DIR_ENV] = str(Path(_test_home.name) / "state")
    os.mkdir(os.environ[STATE_DIR_ENV], mode=0o700)
    os.environ.pop("STEER_CONFIG", None)
    os.environ["STEER_TEST_ISOLATION"] = "1"

# Latch before workers start or a test replaces os.environ. Propagate to
# children including python -I and servers launched by node --test.
ISOLATE_AGENTS = os.environ.get("STEER_TEST_ISOLATION") == "1" or bool(os.environ.get("NODE_TEST_CONTEXT"))
if ISOLATE_AGENTS:
    os.environ["STEER_TEST_ISOLATION"] = "1"
    os.environ.pop("DESK_ROUTER_CMD", None)
    os.environ.pop("STEER_PLAYBOOKS_PATH", None)
    os.environ.pop("STEER_ROLES_DIR", None)
    sys.addaudithook(_deny_agent_exec)


def default_state_dir() -> Path:
    """~/.local/state/desk, ignoring STEER_STATE_DIR."""
    return Path.home() / DEFAULT_STATE_SUBDIR


def state_dir(env: Optional[Mapping[str, str]] = None) -> Path:
    """Steer's state dir: STEER_STATE_DIR when set (``~`` expanded), else ~/.local/state/desk.

    ``env`` defaults to ``os.environ``; pass a mapping to resolve against a specific environment.
    """
    source = os.environ if env is None else env
    raw = str(source.get(STATE_DIR_ENV) or "").strip()
    if raw:
        return Path(raw).expanduser()
    return default_state_dir()
