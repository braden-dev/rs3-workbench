"""SQLite access: one writer per database, and short-lived readers, against WAL files.

``knowledge.db`` (rebuildable) and ``workspace.db`` (precious) are always separate
connections and separate transactions: nothing here ATTACHes them, because SQLite cannot
commit atomically across files in WAL mode.

Every write and every checkpoint of a file goes through a single connection, under a lock.
That isn't only tidiness: SQLite before 3.51.3 can corrupt a WAL database when two connections
write or checkpoint at the same instant (https://sqlite.org/wal.html#the_wal_reset_bug), and
Python often ships an older one.
"""

import contextlib
import logging
import sqlite3
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

from rs3_workbench.db.backup import online_backup
from rs3_workbench.db.instance_lock import InstanceLock
from rs3_workbench.db.migrations import apply_migrations, load_migrations, pending_migrations

log = logging.getLogger(__name__)

BUSY_TIMEOUT_MS = 5000
# Longer than any one write takes, including publishing a whole wiki catalogue.
WRITE_LOCK_TIMEOUT_S = 60.0

_WAL_FIX = (3, 51, 3)
# Release branches the fix was backported to: (major, minor) -> first fixed patch.
_WAL_FIX_BACKPORTS = {(3, 50): 7, (3, 44): 6}


def has_wal_reset_fix(version: tuple[int, int, int] = sqlite3.sqlite_version_info) -> bool:
    """Whether this SQLite is safe for concurrent writers in WAL mode."""
    backport = _WAL_FIX_BACKPORTS.get(version[:2])
    return version >= _WAL_FIX or (backport is not None and version[2] >= backport)


def _connect(path: Path) -> sqlite3.Connection:
    # isolation_level=None: transactions are explicit (see Database.read / Database.write).
    conn = sqlite3.connect(
        path, isolation_level=None, check_same_thread=False, timeout=BUSY_TIMEOUT_MS / 1000
    )
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def connect_writer(path: Path) -> sqlite3.Connection:
    conn = _connect(path)
    try:
        # SQLite reports the mode it ended up in rather than failing: on some network file
        # systems, for one, WAL isn't available.
        mode = conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]
        if mode != "wal":
            raise RuntimeError(
                f"{path} opened in '{mode}' journal mode instead of WAL. "
                "Keep the data directory on a local disk."
            )
        conn.execute("PRAGMA synchronous = NORMAL")
    except BaseException:
        conn.close()
        raise
    return conn


def connect_reader(path: Path) -> sqlite3.Connection:
    """A connection that can neither write nor checkpoint."""
    conn = _connect(path)
    conn.execute("PRAGMA wal_autocheckpoint = 0")
    conn.execute("PRAGMA query_only = ON")
    return conn


def verify_fts5(conn: sqlite3.Connection) -> None:
    try:
        conn.execute("CREATE VIRTUAL TABLE temp.fts5_probe USING fts5(value)")
        conn.execute("DROP TABLE temp.fts5_probe")
    except sqlite3.OperationalError as exc:
        raise RuntimeError(
            "This Python's SQLite was built without FTS5, which the workbench requires."
        ) from exc


class Database:
    """A migrated SQLite file plus helpers for explicit read/write transactions."""

    def __init__(self, name: str, path: Path) -> None:
        self.name = name
        self.path = path
        # The only connection that writes or checkpoints. It is held open for the app's
        # lifetime, so a reader is never the last to close, which would also checkpoint.
        self._writer: sqlite3.Connection | None = None
        self._write_lock = threading.Lock()
        self._instance = InstanceLock(path)

    def open(self, *, backup_dir: Path | None = None) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._instance.acquire()
        try:
            self._writer = self._prepare(backup_dir)
        except BaseException:
            self._instance.release()
            raise
        log.info(
            "%s database open: SQLite %s, WAL, single writer%s",
            self.name,
            sqlite3.sqlite_version,
            "" if has_wal_reset_fix() else " (required: this SQLite predates the WAL-reset fix)",
        )

    def _prepare(self, backup_dir: Path | None) -> sqlite3.Connection:
        conn = connect_writer(self.path)
        try:
            verify_fts5(conn)
            migrations = load_migrations(self.name)
            pending = pending_migrations(conn, migrations)
            if backup_dir and pending and len(pending) < len(migrations):
                stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
                target = backup_dir / f"{self.path.stem}-pre-v{pending[-1].version}-{stamp}.db"
                online_backup(conn, target)
            apply_migrations(conn, migrations)
        except BaseException:
            conn.close()
            raise
        return conn

    def close(self) -> None:
        with self._write_lock:
            if self._writer is not None:
                self._writer.close()
                self._writer = None
                self._instance.release()

    @contextlib.contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        """A consistent snapshot. Never blocks on, or is blocked by, the writer."""
        if self._writer is None:
            raise RuntimeError(f"{self.name} database is not open")
        with contextlib.closing(connect_reader(self.path)) as conn:
            conn.execute("BEGIN DEFERRED")
            yield conn
            # Nothing to commit; closing ends the snapshot.

    @contextlib.contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        """The one write transaction at a time, so read-check-write sequences are race-free."""
        if not self._write_lock.acquire(timeout=WRITE_LOCK_TIMEOUT_S):
            raise RuntimeError(f"Timed out waiting to write to the {self.name} database")
        try:
            conn = self._writer
            if conn is None:
                raise RuntimeError(f"{self.name} database is not open")
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                # The connection outlives this transaction, so it must never be left inside it.
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        finally:
            self._write_lock.release()


def open_workspace(path: Path) -> Database:
    db = Database("workspace", path)
    db.open(backup_dir=path.parent / "backups")
    return db


def open_knowledge(path: Path) -> Database:
    """Open the disposable knowledge DB, setting a corrupt file aside and starting empty.

    The rename happens only here, at startup, before any connection is held on the path.
    """
    db = Database("knowledge", path)
    try:
        db.open()
    except sqlite3.DatabaseError as exc:
        # OperationalError etc. mean "locked"/"cannot open", not a damaged file.
        if type(exc) is not sqlite3.DatabaseError:
            raise
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        log.warning("knowledge.db is unreadable (%s); starting from an empty one", exc)
        for suffix in ("", "-wal", "-shm"):
            source = path.with_name(path.name + suffix)
            if source.exists():
                source.rename(source.with_name(f"{path.name}.corrupt-{stamp}{suffix}"))
        db.open()
    return db
