"""P1: one writer per database, on a SQLite and in a journal mode that were actually checked."""

import logging
import re
import sqlite3
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest

from rs3_workbench.config import REPO_ROOT
from rs3_workbench.db import connection
from rs3_workbench.db.connection import (
    Database,
    connect_reader,
    has_wal_reset_fix,
    open_workspace,
)
from rs3_workbench.db.instance_lock import DatabaseInUseError


@pytest.mark.parametrize(
    ("version", "is_fixed"),
    [
        ((3, 44, 5), False),
        ((3, 44, 6), True),
        ((3, 45, 0), False),
        ((3, 46, 1), False),  # Debian's, in the Python image
        ((3, 50, 4), False),  # the project's own venv
        ((3, 50, 7), True),
        ((3, 51, 2), False),
        ((3, 51, 3), True),
        ((3, 55, 0), True),
        ((4, 0, 0), True),
    ],
)
def test_knows_which_versions_have_the_fix(version: tuple[int, int, int], is_fixed: bool) -> None:
    assert has_wal_reset_fix(version) is is_fixed


def test_startup_reports_the_linked_library(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger=connection.__name__):
        open_workspace(tmp_path / "workspace.db").close()
    (message,) = [r.getMessage() for r in caplog.records if "database open" in r.getMessage()]
    assert sqlite3.sqlite_version in message
    assert "WAL" in message


def test_a_journal_mode_other_than_wal_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class NoWal(sqlite3.Connection):
        def execute(self, sql: str, *args: object) -> sqlite3.Cursor:  # type: ignore[override]
            # What SQLite itself does where shared memory isn't available: no error at all.
            return super().execute(sql.replace("journal_mode = WAL", "journal_mode"), *args)

    genuine = sqlite3.connect
    monkeypatch.setattr(
        connection.sqlite3, "connect", lambda *a, **kw: genuine(*a, factory=NoWal, **kw)
    )
    db = Database("workspace", tmp_path / "workspace.db")
    with pytest.raises(RuntimeError, match="journal mode instead of WAL"):
        db.open()
    monkeypatch.undo()
    db.open()  # nothing is left holding the file
    db.close()


def test_writes_never_overlap_and_none_is_lost(tmp_path: Path) -> None:
    db = open_workspace(tmp_path / "workspace.db")
    with db.write() as conn:
        conn.execute("CREATE TABLE counter (n INTEGER)")
        conn.execute("INSERT INTO counter VALUES (0)")
    inside, most = 0, 0
    connections = set()
    gate = threading.Barrier(8)

    def work(_: int) -> None:
        nonlocal inside, most
        gate.wait()
        for _ in range(40):
            with db.write() as conn:
                inside += 1
                most = max(most, inside)
                connections.add(id(conn))
                (n,) = conn.execute("SELECT n FROM counter").fetchone()
                conn.execute("UPDATE counter SET n = ?", (n + 1,))
                inside -= 1
            with db.read() as conn:
                conn.execute("SELECT n FROM counter").fetchone()

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(work, range(8)))
    assert (most, len(connections)) == (1, 1)
    with db.read() as conn:
        assert conn.execute("SELECT n FROM counter").fetchone()[0] == 320
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    db.close()


def test_readers_can_neither_write_nor_checkpoint(tmp_path: Path) -> None:
    db = open_workspace(tmp_path / "workspace.db")
    with db.write() as conn:
        conn.execute("INSERT INTO groups VALUES ('g', 'Bois', 'clan_party', 0, 'now')")
    wal = tmp_path / "workspace.db-wal"
    before = (tmp_path / "workspace.db").read_bytes(), wal.stat().st_size
    assert before[1] > 0
    with closing(connect_reader(tmp_path / "workspace.db")) as reader:
        assert reader.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 0
        with pytest.raises(sqlite3.OperationalError):
            reader.execute("DELETE FROM groups")
        assert reader.execute("SELECT count(*) FROM groups").fetchone()[0] == 1
    assert ((tmp_path / "workspace.db").read_bytes(), wal.stat().st_size) == before
    db.close()


def test_a_failed_write_does_not_poison_the_next(tmp_path: Path) -> None:
    db = open_workspace(tmp_path / "workspace.db")
    for _ in range(3):
        with pytest.raises(sqlite3.IntegrityError), db.write() as conn:
            conn.execute("INSERT INTO groups VALUES ('g', 'Bois', 'nonsense', 0, 'now')")
    with db.write() as conn:
        conn.execute("INSERT INTO groups VALUES ('g', 'Bois', 'clan_party', 0, 'now')")
    db.close()


def test_a_second_process_cannot_open_the_same_files(tmp_path: Path) -> None:
    path = tmp_path / "workspace.db"
    db = open_workspace(path)
    with pytest.raises(DatabaseInUseError):
        open_workspace(path)
    script = (
        "import sys; from pathlib import Path;"
        "from rs3_workbench.db.connection import open_workspace;"
        "open_workspace(Path(sys.argv[1])).close(); print('opened')"
    )

    def other_process() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-c", script, str(path)], capture_output=True, text=True, check=False
        )

    refused = other_process()
    assert refused.returncode != 0
    assert "already open in another" in refused.stderr
    with db.write() as conn:  # and the first is none the worse for it
        conn.execute("INSERT INTO groups VALUES ('g', 'Bois', 'clan_party', 0, 'now')")
    db.close()
    assert "opened" in other_process().stdout


def test_the_image_builds_and_verifies_a_fixed_sqlite() -> None:
    dockerfile = (REPO_ROOT / "Dockerfile").read_text()
    found = re.search(r"sqlite-autoconf-(\d)(\d\d)(\d\d)\d\d\.tar\.gz", dockerfile)
    assert found
    major, minor, patch = map(int, found.groups())
    assert has_wal_reset_fix((major, minor, patch))
    assert re.search(r"ADD --checksum=sha256:[0-9a-f]{64} ", dockerfile)
    # Checked against the library Python really loads, in the image that ships.
    runtime = dockerfile.rsplit("\nFROM ", 1)[1]
    assert "assert has_wal_reset_fix()" in runtime
