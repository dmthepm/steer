"""Opening Steer reads the last agent probes at once: stale-while-revalidate waiting meta with a per-pair merge,
remote gate probes that start alongside local discovery, and a System snapshot that never waits on probes."""
import json
import subprocess
import sys
import threading
import time
import types
import unittest
from unittest import mock

import deck_pwa
import system_status

LOCAL = ("ops", "ops-orchestrator")
REMOTE = ("product", "product-orchestrator")
WORKING = {"working_since": "2026-12-17T20:00:00Z", "agent_state": "working", "live_label": None}
IDLE = {"working_since": None, "agent_state": "idle", "live_label": None}


def fake_app(provider):
    """DeckApp's waiting-meta methods on a bare object: no database, no threads (kicks are recorded)."""
    app = types.SimpleNamespace(
        _async_waiting_meta=True, working_starts_provider=provider, _bg_lock=threading.Lock(),
        _waiting_snapshot={"key": None, "at": 0.0, "data": {}, "misses": {}}, _waiting_status=threading.local(), kicked=[],
    )
    app._kick_background = lambda name, fn: app.kicked.append(name)
    for name in ("_waiting_meta", "_refresh_waiting_meta", "_last_waiting_status"):
        setattr(app, name, types.MethodType(getattr(deck_pwa.DeckApp, name), app))
    return app


def seed(app, data, *, age, key=(LOCAL, REMOTE), misses=None):
    app._waiting_snapshot = {"key": tuple(sorted(key)), "at": time.monotonic() - age, "data": dict(data),
                             "misses": dict(misses or {})}


class WaitingMetaSwrTests(unittest.TestCase):
    def test_an_old_snapshot_is_served_with_its_age_and_refreshed_never_dropped(self):
        app = fake_app(lambda targets, **_kw: {})
        seed(app, {REMOTE: WORKING}, age=600)
        self.assertEqual(app._waiting_meta([LOCAL, REMOTE]), {REMOTE: WORKING})
        status = app._last_waiting_status()
        self.assertFalse(status["fresh"])
        self.assertGreaterEqual(status["age_s"], 600)
        self.assertEqual(app.kicked, ["waiting-meta"])

    def test_a_recent_complete_snapshot_is_fresh_and_not_refreshed(self):
        app = fake_app(lambda targets, **_kw: {})
        seed(app, {REMOTE: WORKING}, age=5)
        app._waiting_meta([REMOTE, LOCAL])
        self.assertEqual(app._last_waiting_status()["fresh"], True)
        self.assertEqual(app.kicked, [])
        # 15 s old: still fresh for the reader (under 60 s) but refreshed in the background.
        seed(app, {REMOTE: WORKING}, age=20)
        app._waiting_meta([REMOTE, LOCAL])
        self.assertEqual((app._last_waiting_status()["fresh"], app.kicked), (True, ["waiting-meta"]))
        seed(app, {REMOTE: WORKING}, age=60)
        app._waiting_meta([REMOTE, LOCAL])
        self.assertFalse(app._last_waiting_status()["fresh"])

    def test_a_target_the_snapshot_never_probed_is_not_fresh(self):
        app = fake_app(lambda targets, **_kw: {})
        seed(app, {LOCAL: WORKING}, age=1, key=(LOCAL,))
        self.assertEqual(app._waiting_meta([LOCAL, REMOTE]), {LOCAL: WORKING})
        self.assertEqual((app._last_waiting_status()["fresh"], app.kicked), (False, ["waiting-meta"]))
        cold = fake_app(lambda targets, **_kw: {})
        cold._waiting_meta([LOCAL])
        self.assertEqual(cold._last_waiting_status(), {"age_s": None, "fresh": False})
        self.assertEqual(cold._last_waiting_status(), {"age_s": None, "fresh": True}, "read once: no probe asked is fresh")

    def test_a_partial_refresh_keeps_an_unanswered_pairs_last_value(self):
        def provider(targets, *, report=None):
            report.update(timed_out=True, answered={LOCAL})
            return {LOCAL: IDLE}
        app = fake_app(provider)
        seed(app, {LOCAL: WORKING, REMOTE: WORKING}, age=30)
        app._refresh_waiting_meta(tuple(sorted((LOCAL, REMOTE))))
        snap = app._waiting_snapshot
        self.assertEqual(snap["data"], {LOCAL: IDLE, REMOTE: WORKING}, "the timed-out remote keeps working")
        self.assertEqual(snap["misses"], {REMOTE: 1})
        app._waiting_meta([LOCAL, REMOTE])
        self.assertFalse(app._last_waiting_status()["fresh"], "an unanswered pair is not fresh")

    def test_a_finished_probe_that_finds_nothing_clears_the_pair(self):
        def provider(targets, *, report=None):
            report.update(timed_out=True, answered={LOCAL, REMOTE})
            return {LOCAL: IDLE}
        app = fake_app(provider)
        seed(app, {LOCAL: WORKING, REMOTE: WORKING}, age=30)
        app._refresh_waiting_meta(tuple(sorted((LOCAL, REMOTE))))
        self.assertEqual((app._waiting_snapshot["data"], app._waiting_snapshot["misses"]), ({LOCAL: IDLE}, {}))

    def test_four_refreshes_in_a_row_without_an_answer_drop_the_old_working_state(self):
        calls = []

        def provider(targets, *, report=None):
            calls.append(1)
            if len(calls) == 2:
                raise OSError("probe crashed")  # a crash counts as a miss too
            report.update(timed_out=True, answered=set())
            return {}
        app = fake_app(provider)
        seed(app, {REMOTE: WORKING}, age=30, key=(REMOTE,))
        for n in range(1, 5):
            app._refresh_waiting_meta((REMOTE,))
            kept = app._waiting_snapshot["data"]
            self.assertEqual(kept, {REMOTE: WORKING} if n < deck_pwa.WAITING_META_MAX_MISSES else {}, n)
            self.assertEqual(app._waiting_snapshot["misses"], {REMOTE: n})
        # An answer resets the count.
        app.working_starts_provider = lambda targets, *, report=None: {REMOTE: WORKING}
        app._refresh_waiting_meta((REMOTE,))
        self.assertEqual((app._waiting_snapshot["data"], app._waiting_snapshot["misses"]), ({REMOTE: WORKING}, {}))

    def test_a_provider_without_a_report_answers_every_pair(self):
        app = fake_app(lambda targets: {LOCAL: WORKING})
        seed(app, {REMOTE: WORKING}, age=30)
        app._refresh_waiting_meta(tuple(sorted((LOCAL, REMOTE))))
        self.assertEqual((app._waiting_snapshot["data"], app._waiting_snapshot["misses"]), ({LOCAL: WORKING}, {}))


class ParallelProbeTests(unittest.TestCase):
    def run_probe(self, *, ls_sleep=0.0, gate=None, budget=None, fg=None):
        starts = {}
        ls_done = []

        def run(cmd, **kw):
            if cmd[1:] == ["ls", "--json"]:
                time.sleep(ls_sleep)
                ls_done.append(time.monotonic())
                return mock.Mock(returncode=0, stdout=json.dumps({"terminals": [
                    {"address": "t20", "name": LOCAL[1], "state": "live"}]}))
            starts["gate"] = time.monotonic()
            return gate(cmd, kw) if gate else mock.Mock(returncode=0, stdout=json.dumps(
                {"result": {"agent": {"agent_status": "working", "status_ms": 1796750050000, "labels": {}}}}))

        def foreground(_hc, addr, name, _env, *, timeout=None, timed_out_ev=None):
            return fg() if fg else ("idle", "claude", {"address": addr, "state": "live", "labels": {}})

        report = {}
        patches = [
            mock.patch.dict(system_status._WAIT_META_CACHE, {"key": None, "at": 0.0, "data": {}}),
            mock.patch.object(system_status, "_routes_local", side_effect=lambda owner: owner == LOCAL[0]),
            mock.patch.object(system_status.shutil, "which", return_value=sys.executable),
            mock.patch.object(system_status.subprocess, "run", side_effect=run),
            mock.patch.object(system_status, "_hc_get_foreground", side_effect=foreground),
        ]
        if budget is not None:
            patches.append(mock.patch.object(system_status, "WAIT_META_BUDGET_SEC", budget))
        for patcher in patches:
            patcher.start()
        try:
            result = system_status.collect_verified_waiting_meta([LOCAL, REMOTE], report=report)
            cached = system_status._WAIT_META_CACHE["key"]
        finally:
            for patcher in reversed(patches):
                patcher.stop()
        return result, report, starts, ls_done, cached

    def test_a_remote_gate_probe_starts_before_local_discovery_finishes(self):
        result, report, starts, ls_done, cached = self.run_probe(ls_sleep=0.4)
        self.assertLess(starts["gate"], ls_done[0], "the remote probe ran alongside hc ls")
        self.assertEqual(result[REMOTE]["agent_state"], "working")
        self.assertEqual(result[LOCAL]["agent_state"], "idle")
        self.assertEqual(report, {"timed_out": False, "answered": {LOCAL, REMOTE}})
        self.assertIsNotNone(cached)

    def test_a_timed_out_remote_probe_is_reported_unanswered_and_never_cached(self):
        def slow_gate(cmd, kw):
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=kw.get("timeout"))
        result, report, _starts, _ls, cached = self.run_probe(gate=slow_gate)
        self.assertEqual(result, {LOCAL: {"working_since": None, "agent_state": "idle", "live_label": None}})
        self.assertEqual(report, {"timed_out": True, "answered": {LOCAL}})
        self.assertIsNone(cached)

    def test_both_probes_name_the_model_on_the_launch_argv(self):
        argv = ["claude", "--model", "claude-opus-5-6", "--effort", "high"]
        gate = lambda cmd, kw: mock.Mock(returncode=0, stdout=json.dumps({"result": {"agent": {
            "agent_status": "working", "agent": "codex", "argv": ["codex", "-m", "gpt-6-sol"], "labels": {}}}}))
        result, *_ = self.run_probe(gate=gate, fg=lambda: ("idle", "claude", {"state": "live", "labels": {}, "foreground": {"argv": argv}}))
        self.assertEqual((result[LOCAL]["model"], result[LOCAL]["effort"]), ("claude-opus-5-6", "high"))
        self.assertEqual((result[REMOTE]["model"], result[REMOTE].get("effort")), ("gpt-6-sol", None))

    def test_an_unknown_local_foreground_is_no_verdict_but_a_live_shell_is(self):
        _r, report, *_ = self.run_probe(fg=lambda: ("unknown", "", {}))
        self.assertEqual(report["answered"], {REMOTE})
        _r, report, *_ = self.run_probe(fg=lambda: ("shell", "bash", {}))
        self.assertEqual(report["answered"], {LOCAL, REMOTE})

    def test_a_failed_gate_probe_is_no_verdict(self):
        _r, report, *_ = self.run_probe(gate=lambda cmd, kw: mock.Mock(returncode=2, stdout=""))
        self.assertEqual(report["answered"], {LOCAL})


def snapshot(collected_at):
    """The smallest snapshot collect_snapshot's per-read enrichment accepts: a quiet machine, no teams."""
    return {"collected_at": collected_at, "pulse": [], "fleet": [], "pools": [], "incident_watch": None,
            "machine": {"psi": {}, "ram": {}, "swap": {"used_pct": None}, "disks": []}}


class CachedFailedProbeTests(unittest.TestCase):
    """A failed probe (gate-prompt non-zero) is not a verdict, and a cache hit inside the TTL must not make it one."""

    def test_a_repeat_read_of_a_failed_probe_keeps_it_unanswered_and_the_old_working_row(self):
        gate_calls = []

        def run(cmd, **kw):
            if cmd[1:] == ["ls", "--json"]:
                return mock.Mock(returncode=0, stdout=json.dumps({"terminals": [
                    {"address": "t20", "name": LOCAL[1], "state": "live"}]}))
            gate_calls.append(cmd)
            return mock.Mock(returncode=2, stdout="")

        reports = []

        def provider(targets, *, report=None):
            got = system_status.collect_verified_waiting_meta(targets, report=report)
            reports.append({k: (set(v) if isinstance(v, set) else v) for k, v in report.items()})
            return got
        app = fake_app(provider)
        seed(app, {LOCAL: IDLE, REMOTE: WORKING}, age=30)
        want = tuple(sorted((LOCAL, REMOTE)))
        with mock.patch.dict(system_status._WAIT_META_CACHE, {"key": None, "at": 0.0, "data": {}}), \
                mock.patch.object(system_status, "_routes_local", side_effect=lambda owner: owner == LOCAL[0]), \
                mock.patch.object(system_status.shutil, "which", return_value=sys.executable), \
                mock.patch.object(system_status.subprocess, "run", side_effect=run), \
                mock.patch.object(system_status, "_hc_get_foreground",
                                  return_value=("idle", "claude", {"address": "t20", "state": "live", "labels": {}})):
            for _ in range(2):
                app._refresh_waiting_meta(want)
            self.assertIsNotNone(system_status._WAIT_META_CACHE["key"], "the second read came from the cache")
        self.assertEqual(len(gate_calls), 1, "one gate probe: the repeat read was a cache hit inside the TTL")
        self.assertEqual(reports, [{"timed_out": False, "answered": {LOCAL}}] * 2)
        self.assertEqual(app._waiting_snapshot["data"][REMOTE], WORKING, "the retained working row survives both reads")
        self.assertEqual(app._waiting_snapshot["misses"], {REMOTE: 2})
        app._waiting_meta([LOCAL, REMOTE])
        self.assertFalse(app._last_waiting_status()["fresh"], "no new evidence: not fresh")


class SystemSnapshotSwrTests(unittest.TestCase):
    KEY = (None, True, system_status.QUOTA_DIR)

    def setUp(self):
        self.collects = []
        self.release = threading.Event()
        self.release.set()

        def collect(cache_key, *, force=False, allow_bg_refresh=True):
            self.collects.append(threading.current_thread().name)
            self.release.wait(5)
            snap = snapshot("2026-12-17T20:59:00Z")
            system_status._CACHE = {"key": cache_key, "at": time.monotonic(), "data": snap}
            return snap
        for patcher in (mock.patch.object(system_status, "_collect_system_snapshot", side_effect=collect),
                        mock.patch.object(system_status, "load_boxes_state", return_value={}),
                        mock.patch.object(system_status, "_CACHE", {"at": 0.0, "data": None})):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(lambda: system_status.wait_for_background_refresh(timeout=5))

    def cache(self, age):
        system_status._CACHE = {"key": self.KEY, "at": time.monotonic() - age,
                                "data": snapshot("2026-12-17T20:00:00Z")}

    def timed(self, **kw):
        t0 = time.monotonic()
        snap = system_status.collect_snapshot(**kw)
        return snap, time.monotonic() - t0

    def test_a_stale_snapshot_answers_at_once_and_refreshes_once_in_the_background(self):
        self.cache(age=300)
        self.release.clear()
        snap, took = self.timed()
        self.assertLess(took, 0.2)
        self.assertEqual(snap["collected_at"], "2026-12-17T20:00:00Z", "its real age, for the client to show")
        snap, took = self.timed()  # the refresh is still running: no second one
        self.assertLess(took, 0.2)
        self.release.set()
        system_status.wait_for_background_refresh(timeout=5)
        self.assertEqual(self.collects, ["desk-pulse-refresh"])
        self.assertEqual(self.timed()[0]["collected_at"], "2026-12-17T20:59:00Z")

    def hold_lock(self, seconds):
        held = threading.Event()

        def hold():
            with system_status._CACHE_LOCK:
                held.set()
                time.sleep(seconds)
        holder = threading.Thread(target=hold)
        holder.start()
        held.wait(2)
        return holder

    def test_a_busy_lock_never_holds_a_fresh_read(self):
        self.cache(age=1)
        holder = self.hold_lock(0.5)  # another thread's collect, never this one (a wait here would deadlock)
        snap, took = self.timed()
        holder.join()
        self.assertLess(took, 0.2)
        self.assertEqual((snap["collected_at"], self.collects), ("2026-12-17T20:00:00Z", []))

    def test_refresh_and_a_first_read_still_wait_for_the_probes(self):
        snap, _took = self.timed()  # nothing cached yet
        self.assertEqual((snap["collected_at"], self.collects), ("2026-12-17T20:59:00Z", ["MainThread"]))
        self.cache(age=1)
        holder = self.hold_lock(0.3)
        snap, took = self.timed(force=True)
        holder.join()
        self.assertGreaterEqual(took, 0.2, "force=True waits for the running collect")
        self.assertEqual(self.collects, ["MainThread", "MainThread"])


if __name__ == "__main__":
    unittest.main()
