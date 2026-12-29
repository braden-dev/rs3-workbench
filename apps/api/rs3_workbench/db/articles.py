"""Wiki articles to read in the app, cached in ``knowledge.db`` after sanitising."""

import json
import sqlite3
from collections.abc import Iterable
from datetime import datetime

from rs3_workbench.adapters.wiki_html import SANITISER_VERSION
from rs3_workbench.adapters.wiki_pages import RenderedPage, WikiSection
from rs3_workbench.adapters.wiki_places import Spot
from rs3_workbench.clock import iso, parse_iso
from rs3_workbench.db.places import note_map_version
from rs3_workbench.db.saved import Saved

# Some hundred kilobytes each. The ones fetched longest ago make room for new ones.
MAX_ARTICLES = 400


def load(conn: sqlite3.Connection, title: str) -> Saved[RenderedPage] | None:
    row = conn.execute(
        "SELECT * FROM wiki_articles WHERE sanitiser_version = ? AND page_name = coalesce("
        "(SELECT page_name FROM wiki_article_redirects WHERE title = ?), ?)",
        (SANITISER_VERSION, title, title),
    ).fetchone()
    return _from_row(row) if row else None


def load_later_revision(conn: sqlite3.Connection, page: RenderedPage) -> Saved[RenderedPage] | None:
    """A saved copy of this very page that was edited since, whatever either is called.

    Moving a page is an edit too, so the later revision also knows its name best.
    """
    row = conn.execute(
        "SELECT * FROM wiki_articles WHERE sanitiser_version = ? AND page_id = ? AND revid > ?"
        " ORDER BY revid DESC LIMIT 1",
        (SANITISER_VERSION, page.page_id, page.revid),
    ).fetchone()
    return _from_row(row) if row else None


def _from_row(row: sqlite3.Row) -> Saved[RenderedPage]:
    page = RenderedPage(
        title=row["title"],
        page=row["page_name"],
        page_id=row["page_id"],
        revid=row["revid"],
        sections=[WikiSection.model_validate(s) for s in json.loads(row["sections_json"])],
        html=row["html"],
        maps=[Spot.model_validate(s) for s in json.loads(row["maps_json"])],
    )
    return Saved(page, parse_iso(row["fetched_at"]))


def save(
    conn: sqlite3.Connection, page: RenderedPage, *, asked_for: str, fetched_at: datetime
) -> None:
    # Both titles start afresh: one can have been a redirect, or a page, until now.
    delete(conn, {page.page, asked_for})
    note_map_version(conn, page.map_version, fetched_at)
    conn.execute(
        "INSERT INTO wiki_articles (page_name, page_id, revid, title, sections_json, html,"
        " maps_json, sanitiser_version, fetched_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (
            page.page,
            page.page_id,
            page.revid,
            page.title,
            json.dumps([s.model_dump() for s in page.sections], ensure_ascii=False),
            page.html,
            json.dumps([s.model_dump() for s in page.maps]),
            SANITISER_VERSION,
            iso(fetched_at),
        ),
    )
    if asked_for != page.page:
        conn.execute(
            "INSERT INTO wiki_article_redirects (title, page_name) VALUES (?, ?)",
            (asked_for, page.page),
        )
    conn.execute(
        "DELETE FROM wiki_articles WHERE page_name IN (SELECT page_name FROM wiki_articles"
        " ORDER BY fetched_at DESC, rowid DESC LIMIT -1 OFFSET ?)",
        (MAX_ARTICLES,),
    )


def delete(conn: sqlite3.Connection, titles: Iterable[str]) -> None:
    """Forget these pages, and that these titles led to others."""
    rows = [(title,) for title in titles]
    conn.executemany("DELETE FROM wiki_articles WHERE page_name = ?", rows)
    conn.executemany("DELETE FROM wiki_article_redirects WHERE title = ?", rows)


def delete_all(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM wiki_articles")
