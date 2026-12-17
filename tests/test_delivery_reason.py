"""delivery_reason maps transport detail to a fixed label and withholds anything it does not recognise."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import hc_transport
from steer_validate import delivery_reason

WITHHELD = "transport error (details withheld)"


class DeliveryReasonTests(unittest.TestCase):
    def test_the_transport_readiness_refusals_get_their_own_labels(self):
        expected = {"blocked": "agent blocked", "error": "agent errored", "offline": "agent offline"}
        for state, label in expected.items():
            with self.subTest(state=state):
                status, detail = hc_transport.HCTransport._readiness_refusal("claude", "claude", state, 0.0)
                self.assertEqual((status, detail), ("error", f"agent is {state}"))
                self.assertEqual(delivery_reason(detail), label)

    def test_state_equals_forms_match_the_same_labels(self):
        for raw, label in (("agent state=blocked", "agent blocked"), ("agent state=error", "agent errored"),
                           ("agent state=offline", "agent offline"), ("AGENT IS OFFLINE", "agent offline")):
            with self.subTest(raw=raw):
                self.assertEqual(delivery_reason(raw), label)

    def test_unknown_errors_still_withhold_their_details(self):
        for raw in ("agent is unavailable", "Traceback: KeyError('token=abc123')", "error", "offline mode",
                    "agent is unreachable: key sk-live-123"):
            with self.subTest(raw=raw):
                self.assertEqual(delivery_reason(raw), WITHHELD)

    def test_existing_labels_and_empty_input_are_unchanged(self):
        self.assertEqual(delivery_reason(""), "")
        self.assertEqual(delivery_reason(None), "")
        self.assertEqual(delivery_reason("terminal not found"), "terminal not found")
        self.assertEqual(delivery_reason("agent busy"), "agent busy")
        self.assertEqual(delivery_reason("foreground pid 12 changed during verification"), "target verification failed")


if __name__ == "__main__":
    unittest.main()
