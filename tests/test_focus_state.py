#!/usr/bin/env python3
"""Unit tests for fail-closed Current Focus loader (focus_state.py), /api/system, and demo_mode."""

from __future__ import annotations

import contextlib
import datetime as dt
import functools
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import demo_mode
import desk_d
import focus_state
import steer_config
import system_status


class _NoopTransport:
    def deliver(self, owner, target_agent, prompt_text):
        return ("delivered", "ok")


class FocusStateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="steer-focus-")
        self.addCleanup(self.tmp.cleanup)
        self.state_dir = Path(self.tmp.name) / "state"
        self.state_dir.mkdir(mode=0o700)

    def _write_focus(self, payload, *, mode: int = 0o600) -> Path:
        p = self.state_dir / "focus.json"
        if isinstance(payload, bytes):
            p.write_bytes(payload)
        elif isinstance(payload, str):
            p.write_text(payload, encoding="utf-8")
        else:
            p.write_text(json.dumps(payload), encoding="utf-8")
        os.chmod(p, mode)
        return p

    def test_fail_closed_missing_symlink_bad_mode_oversize_and_malformed(self) -> None:
        # Missing file -> {}
        self.assertEqual(focus_state.load_focus_state(self.state_dir, allowed_owners=["ops"]), {})
        self.assertEqual(focus_state.load_focus_state(None, allowed_owners=["ops"]), {})

        # Symlinked focus.json -> {}
        real_f = Path(self.tmp.name) / "real-focus.json"
        real_f.write_text(json.dumps({"owners": {"ops": {"headline": "Deploy"}}}), encoding="utf-8")
        os.chmod(real_f, 0o600)
        sym = self.state_dir / "focus.json"
        sym.symlink_to(real_f)
        self.assertEqual(focus_state.load_focus_state(self.state_dir, allowed_owners=["ops"]), {})
        sym.unlink()

        # Symlinked parent dir -> {}
        sym_dir = Path(self.tmp.name) / "sym-state"
        sym_dir.symlink_to(self.state_dir)
        self._write_focus({"owners": {"ops": {"headline": "Deploy"}}}, mode=0o600)
        self.assertEqual(focus_state.load_focus_state(sym_dir, allowed_owners=["ops"]), {})

        # Group-writable / world-writable -> {}
        for bad_mode in (0o620, 0o664, 0o666):
            self._write_focus({"owners": {"ops": {"headline": "Deploy"}}}, mode=bad_mode)
            self.assertEqual(focus_state.load_focus_state(self.state_dir, allowed_owners=["ops"]), {})

        # Oversize (> 256 KiB) -> {}
        big = '{"owners":{"ops":{"headline":"' + ("x" * (focus_state.FOCUS_MAX_BYTES + 32)) + '"}}}'
        self._write_focus(big, mode=0o600)
        self.assertEqual(focus_state.load_focus_state(self.state_dir, allowed_owners=["ops"]), {})

        # Malformed JSON & non-dict owners -> {}
        self._write_focus("{not valid json", mode=0o600)
        self.assertEqual(focus_state.load_focus_state(self.state_dir, allowed_owners=["ops"]), {})
        self._write_focus({"owners": ["ops"]}, mode=0o600)
        self.assertEqual(focus_state.load_focus_state(self.state_dir, allowed_owners=["ops"]), {})

    def test_sanitizes_schema_caps_lists_and_filters_unknown_owners(self) -> None:
        raw = {
            "owners": {
                "product": {
                    "headline": "  Checkout\nV2\tlaunch  ",
                    "summary": "3/5 shipped" + ("!" * 200),
                    "stall_reason": "  quota\tor paused  " + ("x" * 120),
                    "progress_pct": 60,
                    "jobs_cap": 3,
                    "running": [
                        {"title": f"Job {i}", "elapsed": f"{i}m", "model": "Codex"} for i in range(15)
                    ] + [{"title": "   "}],
                    "queued": [{"title": f"Next {i}"} for i in range(25)],
                    "shipped": [{"title": f"Done {i}", "age": "5m ago"} for i in range(15)],
                    "updated_at": "2026-12-09T07:00:00Z",
                },
                "ops": {
                    "headline": "Healthy",
                    "progress_pct": True,   # bool rejected
                    "jobs_cap": 99,         # out of range rejected
                    "running": [],
                    "queued": [],
                    "shipped": [],
                },
                "empty_headline": {
                    "headline": "   ",
                },
                "unknown_biz": {
                    "headline": "Should never leak",
                },
            }
        }
        self._write_focus(raw, mode=0o600)
        loaded = focus_state.load_focus_state(self.state_dir, allowed_owners=["product", "ops", "empty_headline"])
        self.assertEqual(set(loaded.keys()), {"product", "ops"})

        prod = loaded["product"]
        self.assertEqual(prod["headline"], "Checkout V2 launch")
        self.assertLessEqual(len(prod["summary"]), focus_state.FOCUS_SUMMARY_MAX)
        self.assertTrue(prod["stall_reason"].startswith("quota or paused"))
        self.assertLessEqual(len(prod["stall_reason"]), focus_state.FOCUS_STALL_REASON_MAX)
        self.assertEqual(prod["progress_pct"], 60)
        self.assertEqual(prod["jobs_cap"], 3)
        self.assertEqual(len(prod["running"]), 10)
        self.assertEqual(len(prod["queued"]), 20)
        self.assertEqual(len(prod["shipped"]), 10)
        self.assertEqual(prod["updated_at"], "2026-12-09T07:00:00Z")

        ops = loaded["ops"]
        self.assertNotIn("progress_pct", ops)
        self.assertNotIn("jobs_cap", ops)

    def test_system_snapshot_integrates_focus_and_steer_counts(self) -> None:
        owner = next(iter(system_status._WORKSPACES_BY_ID))
        db_path = self.state_dir / "desk.db"
        d = desk_d.DeskDaemon(db_path, transport=_NoopTransport())
        try:
            d.create_item(
                owner=owner,
                subject="Approve deploy",
                body="Ready to go.",
                kind="question",
                target_agent=f"{owner}-orchestrator",
            )
        finally:
            d.close()

        self._write_focus({
            "owners": {
                owner: {
                    "headline": "Release pipeline",
                    "summary": "1 running",
                    "progress_pct": 50,
                    "jobs_cap": 2,
                    "running": [{"title": "Canary deploy", "elapsed": "5m", "model": "Codex"}],
                    "queued": [{"title": "Post-deploy check"}],
                    "shipped": [{"title": "Build fix", "age": "12m ago"}],
                },
                "unconfigured_owner": {"headline": "Ignored"},
            }
        }, mode=0o600)

        snap = system_status.collect_snapshot(db_path=db_path, force=True, probe_agents=False)
        self.assertIn(owner, snap["focus"])
        self.assertNotIn("unconfigured_owner", snap["focus"])
        self.assertEqual(snap["focus"][owner]["headline"], "Release pipeline")
        self.assertEqual(snap["focus"][owner]["jobs_cap"], 2)
        self.assertEqual(snap["focus"][owner]["running"], [])
        self.assertEqual(snap["steer_counts"].get(owner), 1)

    def test_live_focus_is_projected_again_on_each_read_of_cached_fleet(self) -> None:
        now = 1_800_000_000
        owner, other = "product", "ops"
        stored = {
            "headline": "Release pipeline", "summary": "Prepare the rollout", "jobs_cap": 2,
            "running": [{"title": "Old work", "elapsed": "0m"}],
            "queued": [{"title": "Roll out"}], "shipped": [{"title": "Build"}],
            "stall_reason": "Waiting for capacity",
            "updated_at": dt.datetime.fromtimestamp(now, dt.timezone.utc).isoformat().replace("+00:00", "Z"),
        }
        file = self._write_focus({"owners": {owner: stored}})
        before = file.read_bytes()
        fleet = [
            {"owner": owner, "state": "working", "display_label": "Verify", "model": "claude-opus-5-5", "app": "agy",
             "ticket_meta": {"ticket": "PROD-42"}, "working_started_at": now - 3900,
             "state_since_ts": now - 60},
            {"owner": owner, "state": "idle", "display_label": "Ready", "state_since_ts": now - 3600},
            {"owner": owner, "state": "working", "app": "bash", "display_label": "Bare shell"},
            {"owner": other, "state": "working", "display_label": "Docs", "app": "codex",
             "working_started_at": now + 3600, "state_since_ts": now - 720},
            {"owner": other, "state": "working", "display_label": "/etc/passwd", "app": "token=secret"},
            {"owner": "unconfigured", "state": "working", "display_label": "Ignored"},
        ]
        with mock.patch.object(system_status, "_WORKSPACES_BY_ID", {owner: {}, other: {}}):
            base = system_status.collect_snapshot(force=True, probe_agents=False)
            cached = {**base, "fleet": fleet, "pulse": [{"owner": owner}, {"owner": other}]}
            with mock.patch.object(system_status, "_collect_system_snapshot", return_value=cached), \
                 mock.patch.object(system_status.time, "time", return_value=now) as clock:
                first = system_status.collect_snapshot(db_path=self.state_dir / "desk.db")
                clock.return_value = now + 60
                second = system_status.collect_snapshot(db_path=self.state_dir / "desk.db")
        self.assertEqual(first["focus"][owner], {
            **stored, "running": [{"title": "PROD-42 · Verify", "elapsed": "1h 5m", "model": "claude-opus-5-5", "app": "agy"}],
            "set_age_seconds": 0,
        })
        self.assertEqual(second["focus"][owner]["set_age_seconds"], 60)
        self.assertEqual(second["focus"][owner]["running"][0]["elapsed"], "1h 6m")
        self.assertEqual(first["focus"][other], {
            "headline": "Live work", "queued": [], "shipped": [],
            "running": [{"title": "Docs", "elapsed": "12m", "app": "codex"}, {"title": "Agent"}],
        })
        self.assertEqual(set(first["focus"]), {owner, other})
        self.assertEqual(first["pulse"][0]["focus"], first["focus"][owner])
        self.assertEqual(first["pulse"][1]["focus"], first["focus"][other])
        self.assertEqual(cached["pulse"], [{"owner": owner}, {"owner": other}])
        self.assertEqual(file.read_bytes(), before)

    def test_demo_mode_seeds_generic_focus_and_reconciled_counts(self) -> None:
        cfg = steer_config.load_steer_config(use_starter_only=True)
        snap = demo_mode.build_demo_system_status(cfg, lambda: dt.datetime(2026, 12, 9, 8, 0, tzinfo=dt.timezone.utc))
        self.assertIn("focus", snap)
        self.assertIn("steer_counts", snap)
        self.assertEqual(set(snap["focus"].keys()), {"product", "ops", "personal"})
        # Healthy running state (2 now, 4 next, 3 done, cap 3, 1 for you)
        prod = snap["focus"]["product"]
        self.assertEqual(len(prod["running"]), 2)
        self.assertEqual(len(prod["queued"]), 4)
        self.assertEqual(len(prod["shipped"]), 3)
        self.assertEqual(prod["shipped"][0]["age"], "18m ago")
        self.assertEqual(prod["jobs_cap"], 3)
        self.assertEqual(snap["steer_counts"]["product"], 1)
        # Stalled state (0 now, 3 waiting, stall_reason, 0 for you)
        ops = snap["focus"]["ops"]
        self.assertEqual(ops["running"], [])
        self.assertEqual(len(ops["queued"]), 3)
        self.assertEqual(ops["shipped"], [])
        self.assertEqual(ops["stall_reason"], "quota or paused, nothing running")
        self.assertEqual(snap["steer_counts"]["ops"], 0)
        # Calm clear state (0 now, 0 next, 0 done, 0 for you)
        pers = snap["focus"]["personal"]
        self.assertEqual(pers["running"], [])
        self.assertEqual(pers["queued"], [])
        self.assertEqual(pers["shipped"], [])
        self.assertEqual(snap["steer_counts"]["personal"], 0)


class FocusStaleTests(unittest.TestCase):
    """`stale_focus_owners` and `steer focus stale`: a 0-token freshness check over focus.json."""

    NOW = dt.datetime(2026, 12, 17, 12, 0, tzinfo=dt.timezone.utc)
    _write_focus = FocusStateTests._write_focus

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="steer-focus-")
        self.addCleanup(self.tmp.cleanup)
        self.state_dir = Path(self.tmp.name) / "state"
        self.state_dir.mkdir(mode=0o700)
        import steer_cli

        self.cli = steer_cli
        self.a, self.b, self.c = sorted(steer_cli.ALL_OWNERS)[:3]

    def ago(self, hours: float) -> str:
        return (self.NOW - dt.timedelta(hours=hours)).isoformat().replace("+00:00", "Z")

    def stale(self, **kw):
        return focus_state.stale_focus_owners(self.state_dir, now=self.NOW, **kw)

    def test_fresh_old_missing_and_unparseable_times(self) -> None:
        self._write_focus({"owners": {
            self.a: {"headline": "fresh", "updated_at": self.ago(1)},
            self.b: {"headline": "old", "updated_at": self.ago(50)},
            self.c: {"headline": "never stamped"},
        }})
        self.assertEqual(self.stale(owners=None), [
            {"owner": self.c, "updated_at": None, "age_hours": None, "stale_days": None},
            {"owner": self.b, "updated_at": self.ago(50), "age_hours": 50.0, "stale_days": 2},
        ])
        self._write_focus({"owners": {self.a: {"headline": "x", "updated_at": "yesterday"},
                                      self.b: {"headline": "y", "updated_at": "2026-12-17T10:00:00"},
                                      self.c: {"headline": "z", "updated_at": self.ago(24)}}})
        self.assertEqual([(r["owner"], r["updated_at"]) for r in self.stale(owners=None)],
                         [(self.a, "yesterday"), (self.b, "2026-12-17T10:00:00")])
        self.assertEqual([r["owner"] for r in self.stale(owners=None, max_age_hours=23.9)], [self.a, self.b, self.c])

    def test_named_owners_are_each_checked_and_others_ignored(self) -> None:
        self._write_focus({"owners": {self.a: {"headline": "fresh", "updated_at": self.ago(1)},
                                      self.b: {"headline": "old", "updated_at": self.ago(30)}}})
        self.assertEqual(self.stale(owners=[self.a]), [])
        self.assertEqual(self.stale(owners=[self.a, self.c]),
                         [{"owner": self.c, "updated_at": None, "age_hours": None, "stale_days": None}])
        # The focus.json path itself works as well as its directory.
        self.assertEqual(focus_state.stale_focus_owners(self.state_dir / "focus.json", now=self.NOW, owners=[self.b]),
                         [{"owner": self.b, "updated_at": self.ago(30), "age_hours": 30.0, "stale_days": 1}])

    def test_an_unsafe_focus_file_is_read_as_empty(self) -> None:
        self._write_focus({"owners": {self.a: {"headline": "fresh", "updated_at": self.ago(1)}}}, mode=0o666)
        self.assertEqual(self.stale(owners=None), [])
        self.assertEqual([r["owner"] for r in self.stale(owners=[self.a])], [self.a])

    def run_cli(self, *argv: str, user=None):
        out = io.StringIO()
        pinned = functools.partial(focus_state.stale_focus_owners, now=self.NOW)
        with mock.patch.object(focus_state, "stale_focus_owners", pinned):
            with contextlib.redirect_stdout(out):
                rc = self.cli.main(["focus", "stale", *argv], override_user=user or self.cli.OPERATOR_USERNAME,
                                   db_path=self.state_dir / "desk.db")
        return rc, out.getvalue()

    def test_cli_preflight_exit_codes_and_output(self) -> None:
        self._write_focus({"owners": {self.a: {"headline": "fresh", "updated_at": self.ago(1)},
                                      self.b: {"headline": "old", "updated_at": self.ago(30)}}})
        self.assertEqual(self.run_cli("--owner", self.a, "--preflight"), (10, "No workspace focus older than 24h\n"))
        self.assertEqual(self.run_cli("--preflight"), (0, f"{self.b}: focus 30h old\n"))
        self.assertEqual(self.run_cli("--owner", self.c, "--preflight"), (0, f"{self.c}: focus never set\n"))
        self.assertEqual(self.run_cli("--hours", "48", "--preflight")[0], 10)
        self.assertEqual(self.run_cli("--owner", self.a), (0, "No workspace focus older than 24h\n"))
        rc, out = self.run_cli("--json", "--owner", self.b)
        self.assertEqual((rc, json.loads(out)), (0, {"ok": True, "hours": 24.0, "stale": [
            {"owner": self.b, "updated_at": self.ago(30), "age_hours": 30.0, "stale_days": 1}]}))

    def test_cli_refuses_unknown_owners_bad_hours_and_workspace_callers(self) -> None:
        for argv in (["--owner", "not-a-workspace"], ["--owner", ""], ["--hours", "0"], ["--hours", "nan"],
                     ["--hours", "100000"]):
            rc, out = self.run_cli("--json", *argv)
            self.assertEqual(rc, 1, argv)
            self.assertFalse(json.loads(out)["ok"], argv)
        biz = sorted(self.cli.ALLOWLISTED_BUSINESSES)[0]
        rc, out = self.run_cli("--json", "--preflight", user=f"{biz}-agent")
        self.assertEqual((rc, json.loads(out)), (1, {"ok": False, "error": "steer focus stale runs as the operator"}))


if __name__ == "__main__":
    unittest.main()
