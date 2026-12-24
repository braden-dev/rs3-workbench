"""Versioned SQL migrations: ``sql/<database>/NNNN_name.sql``, applied in order, once."""

import re
import sqlite3
from dataclasses import dataclass
from hashlib import sha256
from importlib import resources

_FILENAME = re.compile(r"^(\d{4})_(\w+)\.sql$")


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str

    @property
    def checksum(self) -> str:
        return sha256(self.sql.encode()).hexdigest()


def load_migrations(database: str) -> list[Migration]:
    folder = resources.files("rs3_workbench.db") / "sql" / database
    found = []
    for entry in folder.iterdir():
        if match := _FILENAME.match(entry.name):
            found.append(Migration(int(match[1]), match[2], entry.read_text("utf-8")))
    return sorted(found, key=lambda m: m.version)


def _applied(conn: sqlite3.Connection) -> dict[int, str]:
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
    ).fetchone()
    if not exists:
        return {}
    return {r["version"]: r["checksum"] for r in conn.execute("SELECT * FROM schema_migrations")}


def pending_migrations(conn: sqlite3.Connection, migrations: list[Migration]) -> list[Migration]:
    applied = _applied(conn)
    newest_known = max((m.version for m in migrations), default=0)
    if applied and max(applied) > newest_known:
        raise RuntimeError(
            f"Database is at schema v{max(applied)}, newer than this build (v{newest_known})."
        )
    for migration in migrations:
        if applied.get(migration.version, migration.checksum) != migration.checksum:
            raise RuntimeError(f"Migration {migration.version:04d} changed after it was applied.")
    return [m for m in migrations if m.version not in applied]


def _statements(script: str) -> list[str]:
    """Split on complete statements; ``executescript`` would commit our transaction."""
    statements, buffer = [], ""
    for line in script.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            statements.append(buffer)
            buffer = ""
    if re.sub(r"--[^\n]*", "", buffer).strip():
        raise ValueError("Migration ends with an incomplete statement")
    return statements


def apply_migrations(conn: sqlite3.Connection, migrations: list[Migration]) -> None:
    """Apply everything pending in one IMMEDIATE transaction, so startups serialize."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " version INTEGER PRIMARY KEY, name TEXT NOT NULL, checksum TEXT NOT NULL,"
            " applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')))"
        )
        for migration in pending_migrations(conn, migrations):
            for statement in _statements(migration.sql):
                conn.execute(statement)
            conn.execute(
                "INSERT INTO schema_migrations (version, name, checksum) VALUES (?, ?, ?)",
                (migration.version, migration.name, migration.checksum),
            )
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
