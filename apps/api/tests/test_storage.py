"""Database files: pragmas, upgrades, backups and recovery."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from rs3_workbench.db import migrations
from rs3_workbench.db.backup import backup_workspace
from rs3_workbench.db.connection import Database, open_knowledge, open_workspace

GROUP = "INSERT INTO groups VALUES ('g', 'Bois', 'clan_party', 0, 'now')"


def test_every_connection_is_configured(tmp_path: Path) -> None:
    db = open_workspace(tmp_path / "workspace.db")
    with db.read() as conn:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    db.close()


def test_failed_transactions_leave_no_trace(tmp_path: Path) -> None:
    db = open_workspace(tmp_path / "workspace.db")

    def explode() -> None:
        with db.write() as conn:
            conn.execute(GROUP)
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        explode()
    with db.read() as conn:
        assert conn.execute("SELECT count(*) FROM groups").fetchone()[0] == 0
    db.close()


def test_backup_is_complete_while_in_use(tmp_path: Path) -> None:
    db = open_workspace(tmp_path / "workspace.db")
    with db.write() as conn:
        conn.execute(GROUP)
    # The row may still be in the WAL only, which copying the file would miss.
    target = backup_workspace(tmp_path / "workspace.db", tmp_path / "backups" / "copy.db")
    with closing(sqlite3.connect(target)) as copy:
        assert copy.execute("SELECT name FROM groups").fetchone() == ("Bois",)
        assert copy.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    assert [p.name for p in target.parent.iterdir()] == ["copy.db"]
    db.close()


def test_upgrades_back_up_first_and_run_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "workspace.db"
    db = open_workspace(path)
    with db.write() as conn:
        conn.execute(GROUP)
    db.close()
    assert not (tmp_path / "backups").exists()

    current = migrations.load_migrations("workspace")
    extra = migrations.Migration(
        version=current[-1].version + 1, name="extra", sql="CREATE TABLE extra (id INTEGER);"
    )
    monkeypatch.setattr(
        "rs3_workbench.db.connection.load_migrations", lambda _name: [*current, extra]
    )
    for _ in range(2):
        db = Database("workspace", path)
        db.open(backup_dir=tmp_path / "backups")
        db.close()
    (backup,) = (tmp_path / "backups").iterdir()
    with closing(sqlite3.connect(backup)) as copy:
        tables = {row[0] for row in copy.execute("SELECT name FROM sqlite_master")}
        assert "extra" not in tables
        assert copy.execute("SELECT name FROM groups").fetchone() == ("Bois",)


def test_broken_knowledge_is_set_aside_but_workspace_never_is(tmp_path: Path) -> None:
    knowledge = tmp_path / "knowledge.db"
    knowledge.write_bytes(b"this is not a database" * 100)
    db = open_knowledge(knowledge)
    with db.read() as conn:
        assert conn.execute("SELECT count(*) FROM items").fetchone()[0] == 0
    db.close()
    assert list(tmp_path.glob("knowledge.db.corrupt-*"))

    workspace = tmp_path / "workspace.db"
    workspace.write_bytes(b"this is not a database" * 100)
    with pytest.raises(sqlite3.DatabaseError):
        open_workspace(workspace)
    assert workspace.read_bytes().startswith(b"this is not")


def test_a_detour_cannot_belong_to_someone_else(tmp_path: Path) -> None:
    db = open_workspace(tmp_path / "workspace.db")
    insert = (
        "INSERT INTO runs (id, owner_type, owner_id, module_id, title, parent_run_id, status,"
        " created_at, updated_at) VALUES (?, 'account', ?, 'core', 't', ?, 'paused', '', '')"
    )
    with db.write() as conn:
        conn.execute(insert, ("parent", "alice", None))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(insert, ("child", "bob", "parent"))
    db.close()
