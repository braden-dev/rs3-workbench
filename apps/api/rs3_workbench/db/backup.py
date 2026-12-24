"""Backups through SQLite's Online Backup API (safe while the database is in use)."""

import sqlite3
from contextlib import closing
from pathlib import Path


def online_backup(source: sqlite3.Connection, target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".partial")
    partial.unlink(missing_ok=True)
    with closing(sqlite3.connect(partial)) as destination:
        source.backup(destination)
    partial.replace(target)
    return target


def backup_workspace(workspace_path: Path, target: Path) -> Path:
    """Snapshot ``workspace.db`` to ``target``; ``target`` only appears once complete."""
    # Read-only, so that it can run beside the app without ever checkpointing.
    uri = f"{workspace_path.resolve().as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as source:
        return online_backup(source, target)
