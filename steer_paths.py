#!/usr/bin/env python3
"""steer_paths.py: the one place that says where Steer keeps its local state (stdlib only).

The state dir holds desk.db, the deck token, steer.config.json, vapid.json, media and the reading stash.
Set STEER_STATE_DIR to move all of it at once; otherwise it stays at ~/.local/state/desk. The on-disk
"desk" name is a storage contract kept for existing installs, not product wording.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping, Optional

STATE_DIR_ENV = "STEER_STATE_DIR"
DEFAULT_STATE_SUBDIR = Path(".local") / "state" / "desk"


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
