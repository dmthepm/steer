"""Consistent private no-clobber SQLite backup: python3 sqlite_backup.py SOURCE DESTINATION."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import tempfile

from boxes_state import open_state_dir

SIDECARS = ("", "-wal", "-shm", "-journal")


def _exists_in_dir(dir_fd, name):
    try:
        os.lstat(name, dir_fd=dir_fd)
        return True
    except FileNotFoundError:
        return False


def backup(source, destination):
    source, destination = Path(source).absolute(), Path(destination).absolute()
    directory = open_state_dir(destination.parent)
    tmp = None
    try:
        if source.resolve() == destination.resolve():
            raise ValueError("backup destination is the source")
        if any(_exists_in_dir(directory, destination.name + suffix) for suffix in SIDECARS):
            raise FileExistsError("backup destination or SQLite sidecar already exists; use a fresh filename")
        fd, tmp = tempfile.mkstemp(prefix=".backup-", dir=destination.parent)
        os.close(fd)
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src:
            with closing(sqlite3.connect(tmp)) as dst:
                src.backup(dst)
                if dst.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError("backup integrity check failed")
        with open(tmp, "rb") as out:
            os.fsync(out.fileno())
        os.link(Path(tmp).name, destination.name, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    finally:
        if tmp:
            try:
                os.unlink(Path(tmp).name, dir_fd=directory)
            except FileNotFoundError:
                pass
        os.close(directory)


if __name__ == "__main__":
    import sys
    backup(*sys.argv[1:])
