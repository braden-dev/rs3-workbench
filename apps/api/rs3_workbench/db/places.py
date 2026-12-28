"""Where things are, as read from their wiki pages, cached in ``knowledge.db``."""

import re
import sqlite3
from collections.abc import Iterable
from datetime import date, datetime

from rs3_workbench.adapters.wiki_places import PLACE_VERSION, WikiPlace
from rs3_workbench.clock import Clock, iso, parse_iso
from rs3_workbench.db.knowledge import get_state, set_state
from rs3_workbench.db.saved import Saved

# A kilobyte or two each. The ones that nobody has looked at for longest make room for new ones.
MAX_PLACES = 500

# Of the wiki's map tiles. A new version comes with most updates of the game, and it keeps those
# before it: this one is only for when no page with a map on it has been read yet.
FALLBACK_MAP_VERSION = "2026-12-14"
_MAP_VERSION = "map_version"


class PlaceShelf:
    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        # Who was looked at since the last time that anything was saved. It only matters then, and
        # writing it down each time would make a reader wait for whoever else is writing.
        self._used: dict[str, str] = {}

    def load(self, conn: sqlite3.Connection, title: str) -> Saved[WikiPlace] | None:
        row = conn.execute(
            "SELECT * FROM place_cards WHERE place_version = ? AND page_name = coalesce("
            "(SELECT page_name FROM place_card_redirects WHERE title = ?), ?)",
            (PLACE_VERSION, title, title),
        ).fetchone()
        if row is None:
            return None
        self._used[row["page_name"]] = iso(self._clock())
        return _from_row(row)

    def load_later_revision(
        self, conn: sqlite3.Connection, page: WikiPlace
    ) -> Saved[WikiPlace] | None:
        """As in ``articles.py``: a saved copy of this very page that was edited since."""
        row = conn.execute(
            "SELECT * FROM place_cards WHERE place_version = ? AND page_id = ? AND revid > ?"
            " ORDER BY revid DESC LIMIT 1",
            (PLACE_VERSION, page.page_id, page.revid),
        ).fetchone()
        return _from_row(row) if row else None

    def save(
        self, conn: sqlite3.Connection, page: WikiPlace, *, asked_for: str, fetched_at: datetime
    ) -> None:
        # Both titles start afresh: one can have been a redirect, or a page, until now.
        delete(conn, {page.page, asked_for})
        conn.execute(
            "INSERT INTO place_cards (page_name, page_id, revid, card_json, place_version,"
            " fetched_at, used_at) VALUES (?,?,?,?,?,?,?)",
            (
                page.page,
                page.page_id,
                page.revid,
                page.model_dump_json(),
                PLACE_VERSION,
                iso(fetched_at),
                iso(self._clock()),
            ),
        )
        if asked_for != page.page:
            conn.execute(
                "INSERT INTO place_card_redirects (title, page_name) VALUES (?, ?)",
                (asked_for, page.page),
            )
        used, self._used = self._used, {}
        conn.executemany(
            "UPDATE place_cards SET used_at = max(used_at, ?) WHERE page_name = ?",
            [(moment, name) for name, moment in used.items()],
        )
        conn.execute(
            "DELETE FROM place_cards WHERE page_name IN (SELECT page_name FROM place_cards"
            " ORDER BY used_at DESC, rowid DESC LIMIT -1 OFFSET ?)",
            (MAX_PLACES,),
        )
        _note_map_version(conn, page.map_version, fetched_at)


def _from_row(row: sqlite3.Row) -> Saved[WikiPlace]:
    place = WikiPlace.model_validate_json(row["card_json"])
    return Saved(place, parse_iso(row["fetched_at"]))


def delete(conn: sqlite3.Connection, titles: Iterable[str]) -> None:
    """Forget these pages, and that these titles led to others."""
    rows = [(title,) for title in titles]
    conn.executemany("DELETE FROM place_cards WHERE page_name = ?", rows)
    conn.executemany("DELETE FROM place_card_redirects WHERE title = ?", rows)


def delete_all(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM place_cards")


def map_version(conn: sqlite3.Connection) -> str:
    """The newest one seen on any page. A page can have been put together before that."""
    return get_state(conn, _MAP_VERSION) or FALLBACK_MAP_VERSION


def _note_map_version(conn: sqlite3.Connection, version: str | None, seen_at: datetime) -> None:
    if version is None or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", version, re.ASCII):
        return
    try:
        released = date.fromisoformat(version)
    except ValueError:
        return
    # From the future it can't be real, and would never be replaced by one that is.
    if released <= seen_at.date() and version > map_version(conn):
        set_state(conn, _MAP_VERSION, version)
