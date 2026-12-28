"""Turning what someone typed into a typed reference: exact, then alias, then full text."""

import re
import sqlite3
from typing import Literal

from pydantic import BaseModel

from rs3_workbench.db.connection import Database
from rs3_workbench.db.knowledge import REMOVED_QUEST_PAGES, normalise_name

EntityKind = Literal[
    "item", "material", "monster", "quest", "guide", "shop", "artefact", "teleport", "page"
]
MatchKind = Literal["exact", "alias", "search"]

# When one name denotes several things, prefer the one players act on.
_KIND_PRIORITY = {
    kind: rank
    for rank, kind in enumerate(
        ("item", "material", "quest", "teleport", "monster", "shop", "artefact", "guide", "page")
    )
}
_COLUMNS = "e.kind, e.page_name, e.variant, e.name"
# A removed quest and its guide stay saved for as long as the wiki has them.
_IS_CURRENT = f"(e.kind NOT IN ('quest', 'guide') OR e.page_name NOT IN ({REMOVED_QUEST_PAGES}))"


class EntityRef(BaseModel):
    kind: EntityKind
    page_name: str
    name: str
    variant: str | None = None


class EntityMatch(BaseModel):
    ref: EntityRef
    match: MatchKind
    score: float = 0.0


class EntityResolver:
    def __init__(self, knowledge: Database) -> None:
        self._db = knowledge

    def resolve(self, query: str, kinds: set[EntityKind] | None = None) -> EntityMatch | None:
        """The single best exact or alias match. Full-text guesses are never returned here."""
        with self._db.read() as conn:
            found = _exact(conn, query, kinds) or _alias(conn, query, kinds)
        return found[0] if found else None

    def search(
        self, query: str, kinds: set[EntityKind] | None = None, limit: int = 12
    ) -> list[EntityMatch]:
        with self._db.read() as conn:
            matches = [
                *_exact(conn, query, kinds),
                *_alias(conn, query, kinds),
                *_full_text(conn, query, kinds, limit * 3),
            ]
        unique: dict[tuple[str, str], EntityMatch] = {}
        for match in matches:
            unique.setdefault((match.ref.kind, normalise_name(match.ref.name)), match)
        return list(unique.values())[:limit]


def _to_matches(
    rows: list[sqlite3.Row], match: MatchKind, kinds: set[EntityKind] | None
) -> list[EntityMatch]:
    return [
        EntityMatch(
            ref=EntityRef(
                kind=row["kind"],
                page_name=row["page_name"],
                variant=row["variant"],
                name=row["name"],
            ),
            match=match,
            score=row["score"],
        )
        for row in rows
        if kinds is None or row["kind"] in kinds
    ]


def _exact(
    conn: sqlite3.Connection, query: str, kinds: set[EntityKind] | None
) -> list[EntityMatch]:
    rows = conn.execute(
        f"SELECT {_COLUMNS}, 0.0 AS score FROM entities e WHERE norm_name = ? AND {_IS_CURRENT}",
        (normalise_name(query),),
    ).fetchall()
    rows.sort(key=lambda r: (_KIND_PRIORITY[r["kind"]], r["name"].casefold() != query.casefold()))
    return _to_matches(rows, "exact", kinds)


def _alias(
    conn: sqlite3.Connection, query: str, kinds: set[EntityKind] | None
) -> list[EntityMatch]:
    rows = conn.execute(
        f"SELECT {_COLUMNS}, 0.0 AS score FROM entity_aliases a"
        " JOIN entities e ON e.page_name = a.page_name"
        f" WHERE a.norm_alias = ? AND {_IS_CURRENT} ORDER BY e.id",
        (normalise_name(query),),
    ).fetchall()
    rows.sort(key=lambda r: _KIND_PRIORITY[r["kind"]])
    return _to_matches(rows, "alias", kinds)


def _full_text(
    conn: sqlite3.Connection, query: str, kinds: set[EntityKind] | None, limit: int
) -> list[EntityMatch]:
    # Quoted tokens keep user input from being parsed as FTS5 query syntax.
    tokens = re.findall(r"\w+", query)
    if not tokens:
        return []
    expression = " ".join(f'"{token}"*' for token in tokens)
    kind_filter = f" AND e.kind IN ({','.join('?' * len(kinds))})" if kinds else ""
    rows = conn.execute(
        f"SELECT {_COLUMNS}, -bm25(entities_fts, 10.0, 1.0) AS score"
        " FROM entities_fts JOIN entities e ON e.id = entities_fts.rowid"
        f" WHERE entities_fts MATCH ? AND {_IS_CURRENT}{kind_filter}"
        " ORDER BY bm25(entities_fts, 10.0, 1.0), length(e.name) LIMIT ?",
        (expression, *sorted(kinds or ()), limit),
    ).fetchall()
    return _to_matches(rows, "search", kinds)
