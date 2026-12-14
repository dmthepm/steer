"""Regression tests ensuring SQLite connections close deterministically on normal and error paths."""

from __future__ import annotations

import gc
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import desk_d
import preset_runner
import system_status


class _RecordingConnection(sqlite3.Connection):
    """Real SQLite connection that records close() calls and stays reachable for assertions."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.closed_explicitly = False

    def close(self) -> None:
        self.closed_explicitly = True
        super().close()


def _proc_db_fds(db_path: Path) -> int:
    fd_dir = Path("/proc/self/fd")
    if not fd_dir.is_dir():
        return -1
    target = str(db_path.resolve())
    count = 0
    for entry in fd_dir.iterdir():
        try:
            link = os.readlink(entry)
        except OSError:
            continue
        if link == target or link.startswith(target + "-"):
            count += 1
    return count


class SqliteHandleCleanupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "desk.db"
        conn = desk_d.open_db(self.db_path)
        conn.close()

    def _assert_closed(self, conn: sqlite3.Connection) -> None:
        self.assertTrue(getattr(conn, "closed_explicitly", False))
        with self.assertRaises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")

    def test_preset_runner_tick_closes_connection_without_gc(self) -> None:
        opened: list[_RecordingConnection] = []
        real_connect = sqlite3.connect

        def factory(*args, **kwargs):
            kwargs.setdefault("factory", _RecordingConnection)
            c = real_connect(*args, **kwargs)
            opened.append(c)
            return c

        gc_was_enabled = gc.isenabled()
        gc.disable()
        try:
            with mock.patch.object(preset_runner.sqlite3, "connect", side_effect=factory):
                for _ in range(5):
                    preset_runner.tick(self.db_path, {}, dry_run=True)
            self.assertEqual(len(opened), 5)
            for conn in opened:
                self._assert_closed(conn)
            proc_fds = _proc_db_fds(self.db_path)
            if proc_fds >= 0:
                self.assertEqual(proc_fds, 0)
        finally:
            if gc_was_enabled:
                gc.enable()

    def test_system_status_collect_snapshot_closes_on_query_error(self) -> None:
        opened: list[_RecordingConnection] = []
        real_connect = sqlite3.connect

        class _FailingQueryConn(_RecordingConnection):
            def execute(self, sql, *args, **kwargs):
                if "FROM deliveries" in str(sql):
                    raise sqlite3.OperationalError("simulated read failure")
                return super().execute(sql, *args, **kwargs)

        def factory(*args, **kwargs):
            kwargs["factory"] = _FailingQueryConn
            c = real_connect(*args, **kwargs)
            opened.append(c)
            return c

        base_snap = {"fleet": [], "agents": [], "machine": {"swap": {"used_pct": 0}, "disks": []}}
        gc_was_enabled = gc.isenabled()
        gc.disable()
        try:
            with mock.patch.object(system_status.sqlite3, "connect", side_effect=factory), \
                 mock.patch.object(system_status, "_collect_system_snapshot", return_value=base_snap), \
                 mock.patch.object(system_status, "load_boxes_state", return_value={}), \
                 mock.patch.object(system_status.focus_state, "load_focus_state", return_value={}):
                snap = system_status.collect_snapshot(db_path=self.db_path, probe_agents=False, allow_bg_refresh=False)
            self.assertIn("queue", snap)
            self.assertTrue(opened)
            for conn in opened:
                self._assert_closed(conn)
            proc_fds = _proc_db_fds(self.db_path)
            if proc_fds >= 0:
                self.assertEqual(proc_fds, 0)
        finally:
            if gc_was_enabled:
                gc.enable()

    def test_connect_db_closes_connection_if_pragma_fails(self) -> None:
        opened: list[_RecordingConnection] = []
        real_connect = sqlite3.connect

        class _FailingPragmaConn(_RecordingConnection):
            def execute(self, sql, *args, **kwargs):
                if "foreign_keys" in str(sql):
                    raise sqlite3.OperationalError("simulated pragma failure")
                return super().execute(sql, *args, **kwargs)

        def factory(*args, **kwargs):
            kwargs["factory"] = _FailingPragmaConn
            c = real_connect(*args, **kwargs)
            opened.append(c)
            return c

        with mock.patch.object(desk_d.sqlite3, "connect", side_effect=factory):
            with self.assertRaises(sqlite3.OperationalError):
                desk_d.connect_db(self.db_path)
        self.assertEqual(len(opened), 1)
        self._assert_closed(opened[0])

    def test_open_db_closes_connection_if_schema_init_fails(self) -> None:
        opened: list[_RecordingConnection] = []
        real_connect = sqlite3.connect

        class _FailingSchemaConn(_RecordingConnection):
            def executescript(self, sql):
                raise sqlite3.OperationalError("simulated schema failure")

        def factory(*args, **kwargs):
            kwargs["factory"] = _FailingSchemaConn
            c = real_connect(*args, **kwargs)
            opened.append(c)
            return c

        with mock.patch.object(desk_d.sqlite3, "connect", side_effect=factory):
            with self.assertRaises(sqlite3.OperationalError):
                desk_d.open_db(self.db_path)
        self.assertEqual(len(opened), 1)
        self._assert_closed(opened[0])

    def test_desk_daemon_init_closes_owned_connection_on_failure_and_keeps_on_success(self) -> None:
        real_connect = sqlite3.connect

        class _FailingQueryOnlyConn(_RecordingConnection):
            def execute(self, sql, *args, **kwargs):
                if "query_only" in str(sql):
                    raise sqlite3.OperationalError("simulated query_only failure")
                return super().execute(sql, *args, **kwargs)

        supplied = real_connect(str(self.db_path), factory=_FailingQueryOnlyConn)
        with self.assertRaises(sqlite3.OperationalError):
            desk_d.DeskDaemon(db_path=self.db_path, conn=supplied)
        self._assert_closed(supplied)

        good = real_connect(str(self.db_path), factory=_RecordingConnection)
        daemon = desk_d.DeskDaemon(db_path=self.db_path, conn=good)
        try:
            self.assertFalse(good.closed_explicitly)
            self.assertEqual(daemon.conn.execute("SELECT 1").fetchone()[0], 1)
        finally:
            daemon.close()
        self._assert_closed(good)


if __name__ == "__main__":
    unittest.main()
