#!/usr/bin/env python3
"""Tests for the Herdr Desktop Steer mod and docs/DESIGN.md contract."""

from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HERDR_STEER_DIR = ROOT / "herdr" / "steer"
NODE_TEST_FILES = sorted((HERDR_STEER_DIR / "tests").glob("*.mjs"))


class HerdrSteerModTests(unittest.TestCase):
    def test_node_unit_suite(self) -> None:
        node = shutil.which("node")
        self.assertGreaterEqual(len(NODE_TEST_FILES), 2)
        self.assertIsNotNone(node, "node binary required")
        res = subprocess.run(
            [node, "--test", *map(str, NODE_TEST_FILES)],
            cwd=str(HERDR_STEER_DIR),
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(res.returncode, 0, msg=f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}")

    def test_design_doc_contract(self) -> None:
        design = (ROOT / "docs" / "DESIGN.md").read_text(encoding="utf-8")
        for heading in (
            "# Steer Design System",
            "## 1. The Four Core Primitives",
            "## 2. Strict 2-Tier Progressive Disclosure",
            "## 3. Server-Computed View Model",
            "## 4. Shared Icon Kit",
            "## 5. Three-Theme Semantic Tokens",
            "## 6. Keyboard Triage Contract",
            "## 7. Universal 12-Second Undo",
        ):
            self.assertIn(heading, design)


if __name__ == "__main__":
    unittest.main()
