"""The silent wake's recovery request leaves a tamper-evident rescue record on the role's episode."""
from __future__ import annotations

import datetime as dt
import math
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import desk_d
import hc_transport
import role_contract
import role_wake
import steer_guards
import steer_presets
from test_hc_transport import FakeHC, HiddenCodex
from test_role_contract import CONFIG, ROLE, T0, stamp, write_role

RESCUER = "ops-rescuer"
TARGET = {"address": "1.1", "created_ms": 1_700_000_000_000, "app": "codex", "pid": 4242, "start": 98765}


class RescueRecordTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name).resolve() / "desk.db"
        self.root = Path(tmp.name).resolve() / "roles"
        self.daemon = desk_d.DeskDaemon(self.path)
        self.addCleanup(self.daemon.close)
        self.status = "delivered"
        self.sent: list = []
        self.seen_during_send: list = []
        test = self

        class Transport:
            def _deliver_local_hc(self, target, prompt, env, *, allowed_states, expected_agent):
                test.sent.append((target, expected_agent))
                test.seen_during_send.append(dict(test.episode()))
                return test.status, ""

        for patcher in (mock.patch.object(steer_presets, "preset_timezone", return_value="UTC"),
                        mock.patch.dict(os.environ, {role_contract.ROLES_ENV: str(self.root)}),
                        mock.patch.object(desk_d.DeskDaemon, "scheduled_wake_config_fn", staticmethod(lambda: CONFIG)),
                        mock.patch.object(steer_guards, "recovery_transport", return_value=Transport()),
                        mock.patch.object(steer_guards, "verified_local", return_value=dict(TARGET)),
                        mock.patch.object(steer_guards, "provider_availability", return_value={}),
                        mock.patch.object(steer_guards, "healthy_rescuers", side_effect=lambda *a, **k: iter([RESCUER])),
                        mock.patch.object(steer_guards, "_clock_ms", return_value=0)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.now = T0
        self.dir = write_role(self.root)

    def tick(self, minutes: float = 0) -> str:
        self.now += minutes * 60
        listing = {ROLE: {"state": "idle", "app": "codex", "address": "1.1"},
                   RESCUER: {"state": "idle", "app": "claude", "address": "1.2"}}
        return role_wake.check(CONFIG, db_path=self.path, now=self.now, root=self.root, agents=listing)

    def episode(self) -> dict:
        return role_wake.read_runs(self.daemon.conn).get(ROLE, {})

    def recover(self) -> dict:
        """Stall, deliver the wake, and wait out the unacknowledged fifteen minutes to the one recovery request."""
        self.tick()
        for _ in range(4):
            self.tick(15)
        with self.daemon.conn:
            self.daemon.conn.execute("UPDATE deliveries SET status = 'delivered' WHERE item_id IS NULL")
        self.tick(1)
        for _ in range(14):
            self.tick(1)
        self.assertEqual(self.sent, [])
        self.tick(1)
        self.assertEqual(self.sent, [(RESCUER, ("1.2", "claude"))])
        self.claimed_at = self.now
        return self.episode()

    def test_a_delivered_request_records_rescuer_time_target_and_delivery_millisecond(self) -> None:
        episode = self.recover()
        self.assertEqual(self.seen_during_send[0]["rescuer"], RESCUER, "recorded before the send")
        self.assertEqual(self.seen_during_send[0]["rescue_sent_at"], self.claimed_at)
        self.assertEqual(self.seen_during_send[0]["target"], TARGET)
        self.assertNotIn("rescue_sent_ms", self.seen_during_send[0], "no delivery instant before the send returns")
        self.assertEqual(episode["recovery"], "sent")
        self.assertEqual(episode["rescuer"], RESCUER)
        self.assertEqual(episode["rescue_sent_at"], self.claimed_at)
        self.assertEqual(episode["target"], TARGET)
        self.assertEqual(episode["rescue_sent_ms"], math.ceil(self.claimed_at * 1000))
        self.assertIsInstance(episode["rescue_sent_ms"], int)
        # Later ticks keep the record intact while the recovery agent has its ten minutes.
        for _ in range(5):
            self.tick(1)
        later = self.episode()
        self.assertEqual({k: later.get(k) for k in role_wake.RESCUE_FIELDS},
                         {k: episode[k] for k in role_wake.RESCUE_FIELDS})

    def test_the_record_matches_the_blocked_agents_guards_proof_shape(self) -> None:
        episode = self.recover()
        replaced_ms = episode["rescue_sent_ms"] + 1

        class Live:
            def _lookup_local_term(self, lookup, env, timeout):
                return {"created_ms": replaced_ms}, None

            def _verify_local_term(self, name, term, oldest_age_sec, require_ready):
                return ("1.9", 7, 8, None, None, "codex", "idle"), None

        self.assertEqual(steer_guards.recovery_proof(Live(), ROLE, episode), "successor",
                         "a verified replacement created after delivery is accepted")
        self.assertIsNone(steer_guards.recovery_proof(Live(), ROLE, {k: v for k, v in episode.items()
                                                                       if k != "rescue_sent_ms"}))

    def test_an_uncertain_send_keeps_the_claim_without_a_delivery_millisecond(self) -> None:
        self.status = "uncertain"
        episode = self.recover()
        self.assertEqual((episode["recovery"], episode["rescuer"], episode["rescue_sent_at"], episode["target"]),
                         ("sent", RESCUER, self.claimed_at, TARGET))
        self.assertNotIn("rescue_sent_ms", episode)

    def test_a_failed_send_clears_the_rescue_record(self) -> None:
        self.status = "failed"
        episode = self.recover()
        self.assertEqual(episode["recovery"], "failed")
        for name in ("rescue_sent_at", "rescue_sent_ms", "target"):
            self.assertNotIn(name, episode)

    def test_a_new_claim_drops_a_stale_delivery_millisecond(self) -> None:
        self.tick()
        runs = role_wake.read_runs(self.daemon.conn)
        runs[ROLE].update(rescue_sent_ms=1, rescue_sent_at=T0 - 9999, target={"address": "9.9"})
        with self.daemon.conn:
            role_wake.save_runs(self.daemon.conn, runs)
        self.status = "uncertain"
        role = role_contract.read_role(self.root, ROLE)
        agents = {ROLE: {"state": "idle", "app": "codex", "address": "1.1"},
                  RESCUER: {"state": "idle", "app": "claude", "address": "1.2"}}
        self.assertEqual(role_wake.request_recovery(CONFIG, self.path, role, agents, self.now, 3600), ("sent", RESCUER))
        episode = self.episode()
        self.assertEqual((episode["rescue_sent_at"], episode["target"]), (self.now, TARGET))
        self.assertNotIn("rescue_sent_ms", episode)

    def test_a_settled_send_never_writes_onto_a_newer_episode(self) -> None:
        self.tick()
        with role_wake.contextlib.closing(role_wake.sqlite3.connect(self.path)) as conn:
            self.assertTrue(role_wake._patch_rescue(conn, ROLE, rescuer=RESCUER, rescue_sent_at=self.now + 5))
            conn.commit()
        role_wake._settle_rescue(self.path, ROLE, self.now, rescue_sent_ms=123)
        self.assertNotIn("rescue_sent_ms", self.episode())

    def test_a_delivered_send_whose_record_cannot_be_written_still_counts_as_sent(self) -> None:
        calls = []
        original = role_wake._patch_rescue

        def flaky(conn, slug, **fields):
            calls.append(fields)
            if "rescue_sent_ms" in fields:
                raise role_wake.sqlite3.OperationalError("database is locked")
            return original(conn, slug, **fields)

        with mock.patch.object(role_wake, "_patch_rescue", side_effect=flaky):
            episode = self.recover()
        self.assertEqual(len(calls), 2)
        self.assertEqual((episode["recovery"], episode["rescuer"], episode["target"]), ("sent", RESCUER, TARGET))
        self.assertNotIn("rescue_sent_ms", episode, "reads as an uncertain send: no successor is admitted")

    def test_progress_starts_a_fresh_episode_without_the_old_rescue_record(self) -> None:
        episode = self.recover()
        self.assertIn("rescue_sent_ms", episode)
        role_contract.write_checkpoint(self.dir, role_contract.render_checkpoint(
            ROLE, task="OPS-12", result="Dry run clean", evidence="PR 45 checks green", progress=stamp(self.now),
            next_action="Ship it", next_check_due=stamp(self.now + 3600)))
        self.tick(1)
        fresh = self.episode()
        self.assertNotIn("slot", fresh)
        for name in role_wake.RESCUE_FIELDS + ("recovery",):
            self.assertNotIn(name, fresh)
        self.assertEqual(role_wake._fresh({"progress": 1.0}, 2.0, hold_until=3.0),
                         {"seen_at": 2.0, "idle_sec": 0.0, "progress": 1.0, "hold_until": 3.0})


class IncidentWordingTests(unittest.TestCase):
    def test_only_a_confirmed_wake_is_called_sent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            write_role(Path(tmp))
            role = role_contract.read_role(Path(tmp), ROLE)
        failed = "- Silent wake: could not be delivered"
        for result, line in (("delivered", "- Silent wake: sent once, no progress"),
                             ("uncertain", "- Silent wake: delivery unconfirmed, no progress"),
                             ("failed", failed), ("held", failed), ("missed", failed), ("dismissed", failed), (None, failed)):
            with self.subTest(last_result=result):
                context = role_wake.incident_card(role, {"last_result": result, "recovery": "failed"}, T0)["context"]
                self.assertEqual([ln for ln in context.splitlines() if ln.startswith("- Silent wake")], [line])
        self.assertIn(failed, role_wake.incident_card(role, {}, T0)["context"])


class HiddenCodexWakeTests(unittest.TestCase):
    """The whole ladder against a Codex that hides its executable: only hc and /proc are faked."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name).resolve() / "desk.db"
        self.root = Path(tmp.name).resolve() / "roles"
        self.codex = HiddenCodex(self, name=ROLE)
        self.now = T0
        self.drain = desk_d.DeskDaemon(self.path, transport=self.codex.transport(),
                                       now_fn=lambda: dt.datetime.fromtimestamp(self.now, dt.timezone.utc))
        self.addCleanup(self.drain.close)
        for patcher in (mock.patch.object(steer_presets, "preset_timezone", return_value="UTC"),
                        mock.patch.dict(os.environ, {role_contract.ROLES_ENV: str(self.root)}),
                        mock.patch.object(desk_d.DeskDaemon, "scheduled_wake_config_fn", staticmethod(lambda: CONFIG))):
            patcher.start()
            self.addCleanup(patcher.stop)
        write_role(self.root)

    def tick(self, minutes: float = 0) -> None:
        self.now += minutes * 60
        role_wake.check(CONFIG, db_path=self.path, now=self.now, root=self.root,
                        agents={ROLE: {"state": "done", "app": "codex", "address": "t1"}},
                        recover=lambda *a: ("unavailable", "no recovery agent is configured"))

    def wake(self, hc: FakeHC, drains: int = 1) -> str:
        """Stall, drain the queued wake through the real transport, and return the incident card's wake line."""
        self.tick()
        for _ in range(4):
            self.tick(15)
        with mock.patch.object(hc_transport.subprocess, "run", hc):
            for _ in range(drains):
                self.drain.drain_deliveries()
                self.now += desk_d.RETRY_BACKOFF_SECONDS + 1
        for _ in range(20):
            self.tick(1)
        context, = [row[0] for row in self.drain.conn.execute("SELECT context FROM items WHERE kind = 'question'")]
        return next(line for line in context.splitlines() if line.startswith("- Silent wake"))

    def test_the_wake_reaches_the_terminal_and_the_card_says_sent(self) -> None:
        hc = FakeHC([self.codex.term()])
        self.assertEqual(self.wake(hc), "- Silent wake: sent once, no progress")
        (_, request), = hc.sends
        self.assertEqual(request["params"]["terminal"], "t1")
        self.assertIn(f"You are {ROLE}. Resume from", request["params"]["text"])

    def test_a_foreground_shell_gets_nothing_and_the_card_says_so(self) -> None:
        self.codex.process(tpgid=5151)
        hc = FakeHC([self.codex.term()])
        self.assertEqual(self.wake(hc, drains=desk_d.MAX_DELIVERY_ATTEMPTS), "- Silent wake: could not be delivered")
        self.assertEqual(hc.sends, [])

    def test_an_ambiguous_send_is_never_called_sent(self) -> None:
        hc = FakeHC([self.codex.term()], connect=lambda req: SimpleNamespace(returncode=1, stdout="", stderr=""))
        self.assertEqual(self.wake(hc), "- Silent wake: delivery unconfirmed, no progress")
        self.assertEqual(len(hc.sends), 1)


if __name__ == "__main__":
    unittest.main()
