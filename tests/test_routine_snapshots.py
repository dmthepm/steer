#!/usr/bin/env python3
"""HS431 routine snapshots: runtime.routines[] {owner, snapshot, [snapshot_user]} sources a peer account
exports as read-only JSON. Config validation, the no-follow custody reader, strict schema_version 1
parsing, owner pinning, staleness, /api/system + Routine Inspector, and zero leaks."""

from __future__ import annotations

import datetime as dt
import json
import os
import pwd
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import deck_pwa
import steer_config
import system_status
import system_tiles

TOKEN = "tok-hs431-routine-snapshots-0123456789"
NOW = dt.datetime(2026, 12, 9, 12, 0, tzinfo=dt.timezone.utc).timestamp()


def _iso(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _routine(**kw):
    base = {"id": "morning-brief", "title": "Morning brief", "kind": "routine", "enabled": True, "cron": "0 7 * * *",
            "timezone": "America/Los_Angeles", "expires": None, "on_demand": False, "trigger_label": None,
            "preflight": "collect_orders.py", "skill": "shop-brief", "summary": "Reads overnight orders and sends one card.",
            "last_run_at": "2026-12-09T15:00:00Z", "last_status": "done", "last_duration_ms": 41000,
            "next_run_at": "2026-12-10T15:00:00Z", "consecutive_failures": 0}
    base.update(kw)
    return base


def _doc(owner="shop", routines=None, generated_at=None, **kw):
    doc = {"schema_version": 1, "owner": owner, "generated_at": _iso(NOW - 60) if generated_at is None else generated_at,
           "routines": [_routine()] if routines is None else routines}
    doc.update(kw)
    return doc


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.root = Path(self._td.name).resolve()
        self.box = self.root / "to-shop"
        self.box.mkdir(mode=0o750)
        os.chmod(self.box, 0o750)
        self.path = self.box / "routines.json"

    def write(self, doc, mode=0o640, raw: bytes = None) -> Path:
        self.path.write_bytes(raw if raw is not None else json.dumps(doc).encode("utf-8"))
        os.chmod(self.path, mode)
        return self.path

    def src(self, **kw):
        s = {"owner": "shop", "snapshot": str(self.path)}
        s.update(kw)
        return s

    def rows(self, *srcs):
        return system_status.collect_routines({"runtime": {"routines": list(srcs) or [self.src()]}}, now=NOW)


class SnapshotConfigTests(unittest.TestCase):
    def _cfg(self, routines):
        raw = json.loads(json.dumps(steer_config.DEFAULT_STARTER_CONFIG))
        raw["runtime"]["routines"] = routines
        return steer_config.validate_config(raw)

    def test_snapshot_sources_validate_alongside_direct_sources(self) -> None:
        got = self._cfg([
            {"owner": "Ops", "config": "~/routines.toml", "db": "~/state.db"},
            {"owner": " shop ", "snapshot": " /run/agent-users/to-shop/routines.json ", "snapshot_user": "shop-agent", "x": 1},
            {"owner": "personal", "snapshot": "/run/agent-users/to-personal/routines.json", "snapshot_user": None},
        ])["runtime"]["routines"]
        self.assertEqual(got, [
            {"owner": "ops", "config": "~/routines.toml", "db": "~/state.db"},
            {"owner": "shop", "snapshot": "/run/agent-users/to-shop/routines.json", "snapshot_user": "shop-agent"},
            {"owner": "personal", "snapshot": "/run/agent-users/to-personal/routines.json"},
        ])
        blob = json.dumps(steer_config.client_config_payload(self._cfg(
            [{"owner": "shop", "snapshot": "/run/agent-users/to-shop/routines.json", "snapshot_user": "shop-agent"}])))
        self.assertNotIn("agent-users", blob)
        self.assertNotIn("shop-agent", blob)

    def test_snapshot_sources_reject_mixing_and_bad_users(self) -> None:
        for bad in (
            [{"owner": "shop", "snapshot": "/a.json", "config": "/r.toml"}],
            [{"owner": "shop", "snapshot": "/a.json", "db": "/s.db"}],
            [{"owner": "shop", "snapshot": "/a.json", "skills_dir": "/skills"}],
            [{"owner": "shop", "snapshot": "/a.json", "skills_dirs": ["/skills"]}],
            [{"owner": "shop", "snapshot": ""}],
            [{"owner": "shop", "snapshot": 5}],
            [{"owner": "shop", "snapshot": "/a.json\n"}],
            [{"owner": "shop", "snapshot": "/a.json", "snapshot_user": "Shop"}],
            [{"owner": "shop", "snapshot": "/a.json", "snapshot_user": "1shop"}],
            [{"owner": "shop", "snapshot": "/a.json", "snapshot_user": "shop agent"}],
            [{"owner": "shop", "snapshot": "/a.json", "snapshot_user": "c" * 33}],
            [{"owner": "shop", "snapshot": "/a.json", "snapshot_user": "../root"}],
            [{"owner": "shop", "snapshot": "/a.json", "snapshot_user": 1000}],
            [{"owner": "shop", "config": "/r.toml", "db": "/s.db", "snapshot_user": "shop-agent"}],
            [{"owner": "bad owner", "snapshot": "/a.json"}],
        ):
            with self.assertRaises(ValueError, msg=repr(bad)):
                self._cfg(bad)


class SnapshotLoadTests(_Base):
    def test_valid_snapshot_loads_beside_a_direct_toml_source_with_exact_owner(self) -> None:
        self.write(_doc(routines=[
            _routine(),
            _routine(id="stock-watch", kind="watch", title="Stock watch", cron="*/30 * * * *", timezone=None,
                     preflight="stock_watch.sh", skill=None, summary=None, last_status="quiet"),
            _routine(id="catch-up", on_demand=True, trigger_label="Catch me up button", cron=None, next_run_at=None,
                     last_status=None, preflight=None, skill="catch-up"),
        ]))
        (self.root / "routines.toml").write_text('[routine.nightly]\nschedule = "0 0 * * *"\nmode = "routine"\nskill = "architect"\n')
        rows = self.rows({"owner": "ops", "config": str(self.root / "routines.toml"), "db": str(self.root / "none.db")}, self.src())
        self.assertEqual([(r["owner"], r["id"], r["source"]) for r in rows],
                         [("ops", "nightly", "config"), ("shop", "morning-brief", "snapshot"),
                          ("shop", "stock-watch", "snapshot"), ("shop", "catch-up", "snapshot")])
        self.assertEqual({frozenset(r) for r in rows}.__len__(), 1, "one record shape for every source")
        brief = rows[1]
        self.assertEqual({k: brief[k] for k in ("mode", "kind", "schedule", "timezone", "skill", "enabled", "status",
                                                 "has_preflight", "script_name", "trigger", "title", "summary",
                                                 "snapshot_stale", "next_run_at", "last_run_at")},
                         {"mode": "routine", "kind": "cli_skill", "schedule": "0 7 * * *", "timezone": "America/Los_Angeles",
                          "skill": "shop-brief", "enabled": True, "status": "done", "has_preflight": True,
                          "script_name": "collect_orders.py", "trigger": "schedule", "title": "Morning brief",
                          "summary": "Reads overnight orders and sends one card.", "snapshot_stale": False,
                          "next_run_at": "2026-12-10T15:00:00Z", "last_run_at": "2026-12-09T15:00:00Z"})
        watch = rows[2]
        self.assertEqual((watch["kind"], watch["script_name"], watch["skill"], watch["timezone"], watch["has_preflight"]),
                         ("watch", "stock_watch.sh", "", "UTC", False))
        od = rows[3]
        self.assertEqual((od["trigger"], od["trigger_label"], od["status"], od["schedule"], od["kind"]),
                         ("on-demand", "Catch me up button", "on-demand", "", "skill"))
        tiles = system_tiles.build_tiles({"routines": rows}, now=NOW)
        self.assertIn("routine-morning-brief", {t["id"] for t in tiles})

    def test_unexpected_fields_never_pass_through(self) -> None:
        self.write(_doc(routines=[_routine(prompt="SECRET PROMPT", argv=["/srv/private/x", "--token", "T0K"],
                                           env={"API_KEY": "sk-abcdefghijklmnop"}, cwd="/srv/private/work",
                                           skill_markdown="# RAW SKILL")], extra_top="/srv/private"))
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        blob = json.dumps(rows)
        for leak in ("SECRET PROMPT", "/srv/private", "T0K", "sk-abcdef", "RAW SKILL", str(self.root)):
            self.assertNotIn(leak, blob)

    def test_text_fields_are_bounded_and_control_stripped(self) -> None:
        self.write(_doc(routines=[
            _routine(id="a", title="Morning\x07 ‮brief\n", summary="Line\x00one⁦ " + "x" * 700),
            _routine(id="b", summary="Reads /var/someone/secret.txt each run"),
            _routine(id="c", summary="token: abcdef0123", title="<b>bold</b>"),
        ]))
        by = {r["id"]: r for r in self.rows()}
        self.assertEqual(by["a"]["title"], "Morning brief")
        self.assertLessEqual(len(by["a"]["summary"]), 600)
        self.assertTrue(by["a"]["summary"].startswith("Line one x"))
        self.assertTrue(by["a"]["summary"].endswith("…"))
        self.assertEqual((by["b"]["summary"], by["c"]["summary"], by["c"]["title"]), ("", "", ""),
                         "paths, secrets and markup never reach the summary or title")

    def test_invalid_present_fields_drop_only_that_routine(self) -> None:
        bad = [
            _routine(id="p1", preflight="../evil.py"), _routine(id="p2", preflight="/bin/sh"),
            _routine(id="p3", preflight="run.py --token x"), _routine(id="p4", preflight=".."),
            _routine(id="p5", preflight=["a.py"]), _routine(id="Bad_ID"), _routine(id="k", kind="cli_skill"),
            _routine(id="s1", skill="../x"), _routine(id="st", last_status="pwned"), _routine(id="en", enabled="yes"),
            _routine(id="cr", cron="0 7 * * * ; rm -rf /"), _routine(id="tz", timezone="Not/AZone"),
            _routine(id="ex", expires="tomorrow"), _routine(id="lr", last_run_at="yesterday"),
            _routine(id="d1", last_duration_ms=-1), _routine(id="d2", last_duration_ms=True),
            _routine(id="cf", consecutive_failures=1.5), _routine(id="od", on_demand="true"), "not-an-object",
        ]
        self.write(_doc(routines=[*bad, _routine(id="good")]))
        self.assertEqual([r["id"] for r in self.rows()], ["good"])

    def test_unhashable_values_drop_only_that_row(self) -> None:
        # Row 0 carries an unhashable last_status; it must not raise TypeError and drop row 1.
        self.write(_doc(routines=[_routine(id="row0", last_status=["ok"]), _routine(id="row1", last_status="ok")]))
        self.assertEqual([r["id"] for r in self.rows()], ["row1"])
        unhashable = [
            _routine(id="u1", last_status={"s": "ok"}), _routine(id="u2", kind=["routine"]), _routine(id="u3", kind={"k": 1}),
            _routine(id="u4", preflight={"a": 1}), _routine(id="u5", timezone=["UTC"]), _routine(id="u6", expires=[1]),
            _routine(id="u7", trigger_label=["x"], on_demand=True), _routine(id="u8", skill={"x": 1}),
            _routine(id="u9", cron=["0 7 * * *"]), _routine(id="u10", next_run_at={"t": 1}), _routine(id=["u11"]),
        ]
        self.write(_doc(routines=[*unhashable, _routine(id="good")]))
        self.assertEqual([r["id"] for r in self.rows()], ["good"])

    def test_owner_mismatch_and_schema_version_fail_closed(self) -> None:
        for doc in (_doc(owner="ops"), _doc(owner=None), _doc(schema_version=2), _doc(schema_version="1"),
                    _doc(schema_version=True), _doc(schema_version=1.0), {"owner": "shop", "routines": [_routine()]},
                    _doc(routines={"morning-brief": _routine()}), [_doc()]):
            self.write(doc)
            self.assertEqual(self.rows(), [], repr(doc)[:80])
        # A snapshot never claims another workspace: every row is pinned to the configured owner.
        self.write(_doc(routines=[_routine(owner="ops")]))
        self.assertEqual([r["owner"] for r in self.rows()], ["shop"])
        self.write(_doc(owner="ops"))
        self.assertEqual(self.rows({"owner": "ops", "snapshot": str(self.path)})[0]["owner"], "ops")

    def test_corrupt_json_and_nonfinite_numbers_fail_closed(self) -> None:
        for raw in (b"", b"{", b"\xff\xfe", b'{"schema_version": NaN}', b"[" * 100000,
                    json.dumps(_doc(routines=[_routine(last_duration_ms=1)])).replace("41000", "1").encode().replace(b'"last_duration_ms": 1', b'"last_duration_ms": Infinity')):
            self.write(None, raw=raw)
            self.assertEqual(self.rows(), [], raw[:40])

    def test_routines_capped_at_40_per_source(self) -> None:
        self.write(_doc(routines=[_routine(id=f"r{i}") for i in range(60)]))
        self.assertEqual(len(self.rows()), system_status.ROUTINE_SNAPSHOT_MAX_ROUTINES)

    def test_staleness(self) -> None:
        cases = {
            _iso(NOW - 60): False, _iso(NOW - 3599): False, _iso(NOW + 299): False,
            _iso(NOW - 3601): True, _iso(NOW + 301): True, "not a date": True, "2026-12-09T11:59:00": True,
            "2026-12-09T11:59:00+02:00": True, "2026-12-09T11:59:00+00:00": False,
        }
        for gen, stale in cases.items():
            self.write(_doc(generated_at=gen))
            row = self.rows()[0]
            self.assertIs(row["snapshot_stale"], stale, gen)
            self.assertEqual(row["next_run_at"], None if stale else "2026-12-10T15:00:00Z",
                             "a stale snapshot shows no countdown it cannot vouch for")
        doc = _doc()
        del doc["generated_at"]
        self.write(doc)
        self.assertIs(self.rows()[0]["snapshot_stale"], True)

    def test_expired_and_disabled_follow_the_toml_rules(self) -> None:
        self.write(_doc(routines=[_routine(id="old", expires="2026-12-01"), _routine(id="off", enabled=False)]))
        by = {r["id"]: r for r in self.rows()}
        self.assertEqual((by["old"]["status"], by["off"]["status"]), ("expired", "disabled"))


class SnapshotCustodyTests(_Base):
    def setUp(self) -> None:
        super().setUp()
        self.write(_doc())

    def assertRefused(self, src=None, msg=""):
        self.assertEqual(self.rows(src or self.src()), [], msg)

    def test_baseline_loads(self) -> None:
        self.assertEqual(len(self.rows()), 1)
        os.chmod(self.path, 0o644)
        self.assertEqual(len(self.rows()), 1, "0644 is neither group- nor world-writable")
        os.chmod(self.box, 0o2750)
        self.assertEqual(len(self.rows()), 1, "a 2750 setgid drop dir is fine")

    def test_missing_file_and_missing_dir_are_quietly_empty(self) -> None:
        self.path.unlink()
        with self.assertNoLogs(level="WARNING"):
            self.assertRefused()
            self.assertRefused(self.src(snapshot=str(self.root / "nope" / "routines.json")))

    def test_writable_file_or_parent_is_refused(self) -> None:
        for mode in (0o660, 0o646, 0o666, 0o662):
            os.chmod(self.path, mode)
            self.assertRefused(msg=oct(mode))
        os.chmod(self.path, 0o640)
        for mode in (0o770, 0o757, 0o2770):
            os.chmod(self.box, mode)
            self.assertRefused(msg=oct(mode))

    def test_symlinked_file_and_ancestor_are_refused(self) -> None:
        link = self.box / "link.json"
        os.symlink(self.path, link)
        self.assertRefused(self.src(snapshot=str(link)))
        alias = self.root / "alias"
        os.symlink(self.box, alias)
        self.assertRefused(self.src(snapshot=str(alias / "routines.json")))

    def test_fifo_directory_hardlink_and_oversize_are_refused(self) -> None:
        fifo = self.box / "fifo.json"
        os.mkfifo(fifo, 0o640)
        self.assertRefused(self.src(snapshot=str(fifo)))  # must not block on open
        (self.box / "dir.json").mkdir(mode=0o750)
        self.assertRefused(self.src(snapshot=str(self.box / "dir.json")))
        os.link(self.path, self.box / "hard.json")
        self.assertRefused()
        os.unlink(self.box / "hard.json")
        self.assertEqual(len(self.rows()), 1)
        pad = " " * (system_status.ROUTINE_SNAPSHOT_MAX_BYTES + 1 - len(json.dumps(_doc())))
        self.write(None, raw=json.dumps(_doc()).encode() + pad.encode())
        self.assertRefused(msg="128 KiB + 1")
        self.write(None, raw=json.dumps(_doc()).encode() + pad[:-1].encode())
        self.assertEqual(len(self.rows()), 1, "exactly 128 KiB is fine")

    def test_relative_and_dotdot_paths_are_refused(self) -> None:
        self.assertRefused(self.src(snapshot=os.path.relpath(self.path)))
        self.assertRefused(self.src(snapshot=f"{self.box}/../to-shop/routines.json"))
        self.assertRefused(self.src(snapshot=f"{self.box}/./routines.json"))

    def test_snapshot_user_sets_the_expected_owner_uid(self) -> None:
        me = pwd.getpwuid(os.getuid())
        self.assertEqual(len(self.rows(self.src(snapshot_user=me.pw_name))), 1)
        other = mock.Mock(pw_uid=os.getuid() + 4242)
        with mock.patch.object(system_status.pwd, "getpwnam", return_value=other):
            self.assertRefused(self.src(snapshot_user="shop-agent"), "file and parent owned by the wrong uid")
        with mock.patch.object(system_status.pwd, "getpwnam", side_effect=KeyError("shop-agent")):
            self.assertRefused(self.src(snapshot_user="shop-agent"), "unknown user")

    def test_untrusted_ancestor_owner_is_refused(self) -> None:
        real_fstat = os.fstat
        target = os.stat(self.root).st_ino

        def fstat(fd):
            st = real_fstat(fd)
            if st.st_ino == target:
                vals = list(st)
                vals[4] = os.getuid() + 4242  # st_uid: an ancestor owned by some other non-root account
                return os.stat_result(vals)
            return st

        with mock.patch.object(system_status.os, "fstat", side_effect=fstat):
            self.assertRefused()


class SnapshotInspectorTests(_Base):
    def setUp(self) -> None:
        super().setUp()
        self.write(_doc(routines=[_routine(), _routine(id="stock-watch", kind="watch", skill=None, preflight="stock_watch.sh")]))
        skills = self.root / "skills" / "shop-brief"
        skills.mkdir(parents=True)
        (skills / "SKILL.md").write_text("---\ndescription: LOCAL SKILL MUST NOT SHOW\n---\n# Local\n", encoding="utf-8")
        raw = json.loads(json.dumps(steer_config.DEFAULT_STARTER_CONFIG))
        raw["workspaces"] = [*raw.get("workspaces", []), {"id": "shop", "label": "Shop", "letter": "S"}]
        raw["runtime"]["routines"] = [{"owner": "shop", "snapshot": str(self.path)}]
        raw["runtime"]["skills_dir"] = str(self.root / "skills")
        cfg = steer_config.validate_config(raw)
        self.app = deck_pwa.DeckApp(db_path=self.root / "desk.db", token=TOKEN, dry_run_deliveries=True, config=cfg)
        self.app.get_system_status = lambda force=False: {"routines": system_status.collect_routines(cfg)}
        srv = ThreadingHTTPServer(("127.0.0.1", 0), deck_pwa.make_handler(self.app))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.base = f"http://127.0.0.1:{srv.server_address[1]}"

    def _get(self, path: str):
        req = urllib.request.Request(self.base + path, headers={"Authorization": f"Bearer {TOKEN}"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode("utf-8") or "{}")
            finally:
                exc.close()

    def test_api_system_lists_snapshot_playbooks_for_their_owner(self) -> None:
        status, body = self._get("/api/system")
        self.assertEqual(status, 200)
        self.assertEqual([(r["owner"], r["id"], r["source"]) for r in body["routines"]],
                         [("shop", "morning-brief", "snapshot"), ("shop", "stock-watch", "snapshot")])
        self.assertNotIn(str(self.root), json.dumps(body))

    def test_inspector_serves_summary_and_never_reads_skill_md(self) -> None:
        with mock.patch.object(system_status, "read_skill_md", side_effect=AssertionError("cross-UID SKILL.md read")):
            status, body = self._get("/api/routine/shop/morning-brief")
            self.assertEqual(status, 200)
            self.assertEqual((body["owner"], body["skill_status"], body["skill_markdown"], body["skill_description"]),
                             ("shop", "snapshot", None, "Reads overnight orders and sends one card."))
            status, body = self._get("/api/routine/shop/stock-watch")
            self.assertEqual((status, body["skill_status"], body["kind"]), (200, "snapshot", "watch"))
        self.assertNotIn("LOCAL SKILL", json.dumps(body))
        self.assertIsNone(system_status.resolve_workspace_hook_skill(
            "shop", "catch-up", routines=[{**self.app._runtime_routines()[0], "id": "catch-up"}]),
            "a snapshot playbook never plugs into Steer's own buttons")
        self.assertEqual(self._get("/api/routine/ops/morning-brief")[0], 404)


if __name__ == "__main__":
    unittest.main()
