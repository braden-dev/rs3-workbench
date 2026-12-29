"""Publishes ``adapters/wiki_catalogues.py`` to ``knowledge.db``, always a catalogue at a time."""

import sqlite3
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Any

from rs3_workbench.adapters.wiki_catalogues import CATALOGUES
from rs3_workbench.db.knowledge import BUCKET_TABLES
from rs3_workbench.errors import UpstreamError

Row = dict[str, Any]

# What there is to download, by name -> the table that says how much of it is here.
DOWNLOADS: dict[str, str] = {name: spec.table for name, spec in BUCKET_TABLES.items()} | {
    name: catalogue.tables[0] for name, catalogue in CATALOGUES.items()
}
# How much of a table a new download must at least have.
MIN_SHARE = 0.5


def replace_catalogue(
    conn: sqlite3.Connection, name: str, tables: Mapping[str, Sequence[Row]]
) -> int:
    """In the caller's transaction, so that nobody sees half of it.

    Raises if most of what is here would be gone. The game keeps adding to it, so then it isn't
    the game that has changed, but what the wiki answers.
    """
    for table in CATALOGUES[name].tables:
        now = _amounts(name, tables[table])
        for what, held in _amounts(name, conn.execute(f"SELECT * FROM {table}")).items():
            if now[what] < MIN_SHARE * held:
                raise UpstreamError(
                    f"Kept the saved '{name}': the wiki sent {now[what]} {what} for {table},"
                    f" where there were {held}"
                )
    for table in CATALOGUES[name].tables:
        conn.execute(f"DELETE FROM {table}")
        for row in tables[table]:
            conn.execute(
                f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                tuple(row.values()),
            )
    return len(tables[CATALOGUES[name].tables[0]])


def _amounts(name: str, rows: Iterable[Row | sqlite3.Row]) -> Counter[str]:
    """How many rows there are, for each skill if they are of one, and how many of these have what
    matters most. What it takes to get to a mine is in a bucket of its own, which can go missing
    by itself."""
    amounts: Counter[str] = Counter()
    for row in rows:
        about = dict(row)
        kind = f"rows of {about['skill']}" if CATALOGUES[name].skills else "rows"
        amounts[kind] += 1
        for column in CATALOGUES[name].filled:
            if about[column] is not None:
                amounts[f"{kind} with {column}"] += 1
    return amounts


def pages_in(conn: sqlite3.Connection, name: str) -> Iterator[str]:
    """The pages that it was read from, as far as they gave it a row."""
    table = CATALOGUES[name].tables[0]
    column = "source_page" if table == "resource_nodes" else "page_name"
    return (row[0] for row in conn.execute(f"SELECT DISTINCT {column} FROM {table}"))
