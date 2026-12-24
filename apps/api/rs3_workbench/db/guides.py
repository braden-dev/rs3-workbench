"""Cached quick guides and wiki pages in ``knowledge.db``."""

import json
import sqlite3
from datetime import datetime

from rs3_workbench.adapters.wiki_pages import (
    PARSER_VERSION,
    GuideSection,
    QuestRequirements,
    QuickGuide,
    WikiPage,
)
from rs3_workbench.clock import iso, parse_iso
from rs3_workbench.core.steps import StepDraft
from rs3_workbench.db.knowledge import add_entity


def save_guide(
    conn: sqlite3.Connection, guide: QuickGuide, *, origin: str, fetched_at: datetime
) -> None:
    if not guide.is_usable:
        raise ValueError(f"Refusing to save a guide without steps: {guide.quest_page}")
    conn.execute(
        "INSERT OR REPLACE INTO quest_quick_guides (quest_page, guide_title, source_page_id,"
        " source_revid, quest_revid, content_hash, parser_version, requirements_json,"
        " sections_json, steps_json, origin, fetched_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            guide.quest_page,
            guide.guide_title,
            guide.source_page_id,
            guide.source_revid,
            guide.quest_revid,
            guide.content_hash,
            guide.parser_version,
            guide.requirements.model_dump_json(),
            json.dumps([s.model_dump() for s in guide.sections], ensure_ascii=False),
            json.dumps([s.model_dump() for s in guide.steps], ensure_ascii=False),
            origin,
            iso(fetched_at),
        ),
    )
    _reindex(conn, "guide", guide.quest_page, guide.quest_page, [s.title for s in guide.sections])


def load_guide(conn: sqlite3.Connection, quest: str) -> tuple[QuickGuide, datetime] | None:
    row = conn.execute(
        "SELECT * FROM quest_quick_guides WHERE quest_page = ? AND parser_version = ?",
        (quest, PARSER_VERSION),
    ).fetchone()
    if row is None:
        return None
    guide = QuickGuide(
        quest_page=row["quest_page"],
        guide_title=row["guide_title"],
        source_page_id=row["source_page_id"],
        source_revid=row["source_revid"],
        quest_revid=row["quest_revid"],
        content_hash=row["content_hash"],
        parser_version=row["parser_version"],
        requirements=QuestRequirements.model_validate_json(row["requirements_json"]),
        sections=[GuideSection.model_validate(s) for s in json.loads(row["sections_json"])],
        steps=[StepDraft.model_validate(s) for s in json.loads(row["steps_json"])],
    )
    # Saved by an earlier version that didn't check. Treated as absent, so it is fetched again.
    return (guide, parse_iso(row["fetched_at"])) if guide.is_usable else None


def delete_guide(conn: sqlite3.Connection, quest: str) -> None:
    conn.execute("DELETE FROM quest_quick_guides WHERE quest_page = ?", (quest,))
    conn.execute("DELETE FROM entities WHERE source = 'guide' AND page_name = ?", (quest,))


def save_page(conn: sqlite3.Connection, page: WikiPage, *, fetched_at: datetime) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO wiki_pages (page_name, page_id, revid, content_hash,"
        " extract_text, sections_json, source_url, fetched_at) VALUES (?,?,?,?,?,?,?,?)",
        (
            page.page_name,
            page.page_id,
            page.revid,
            page.content_hash,
            page.extract_text,
            json.dumps(page.sections, ensure_ascii=False),
            page.source_url,
            iso(fetched_at),
        ),
    )
    _reindex(conn, "page", page.page_name, page.page_name, page.sections)


def load_page(conn: sqlite3.Connection, title: str) -> tuple[WikiPage, datetime] | None:
    row = conn.execute("SELECT * FROM wiki_pages WHERE page_name = ?", (title,)).fetchone()
    if row is None:
        return None
    fields = dict(row)
    fetched_at = parse_iso(fields.pop("fetched_at"))
    return WikiPage(sections=json.loads(fields.pop("sections_json")), **fields), fetched_at


def delete_page(conn: sqlite3.Connection, title: str) -> None:
    conn.execute("DELETE FROM wiki_pages WHERE page_name = ?", (title,))
    conn.execute("DELETE FROM entities WHERE source = 'page' AND page_name = ?", (title,))


def _reindex(
    conn: sqlite3.Connection, kind: str, page_name: str, name: str, headings: list[str]
) -> None:
    conn.execute("DELETE FROM entities WHERE source = ? AND page_name = ?", (kind, page_name))
    add_entity(
        conn, kind=kind, page_name=page_name, name=name, body=" ".join(headings), source=kind
    )
