"""Every quest that can be played, with how far one character is, in a useful order."""

import sqlite3
from collections.abc import Callable, Iterable
from datetime import date, datetime
from typing import Any, Literal, NamedTuple, get_args

from pydantic import BaseModel, Field

from rs3_workbench.adapters.quest_order import QuestOrderEntry
from rs3_workbench.adapters.wiki_pages import PARSER_VERSION, QuestRequirements
from rs3_workbench.core.accounts import AccountContext
from rs3_workbench.core.requirements import Requirement
from rs3_workbench.core.skills import canonical_skill
from rs3_workbench.db.knowledge import normalise_name, quest_key
from rs3_workbench.db.quest_order import load_quest_order
from rs3_workbench.modules.quests.eligibility import (
    Progress,
    QuestChecks,
    Source,
    judge,
    skill_checks,
)

QuestType = Literal["quest", "miniquest", "subquest"]
Sort = Literal["optimal", "status", "name", "difficulty", "series", "timeline", "qp", "release"]

DIFFICULTIES = ("Novice", "Intermediate", "Experienced", "Master", "Grandmaster", "Special")
TIMELINE = (
    "Pathfinder",
    "Adventurer",
    "Champion",
    "Heroic",
    "Legendary",
    "World Guardian",
    "Mythic",
    "Age of Chaos",
    "Seasonal",
)


class QuestSummary(BaseModel):
    name: str
    page: str
    quest_id: int | None = None
    quest_type: QuestType | None = None
    subquest_of: str | None = None
    difficulty: str | None = None
    series: str | None = None
    nth_in_series: str | None = None
    start_area: str | None = None
    official_age: str | None = None
    official_timeline: str | None = None
    release_date: str | None = None
    is_members: bool | None = None
    has_guide: bool = False
    # From the wiki's progression guide. None for quests that it leaves out.
    length: str | None = None
    qp: int | None = None
    optimal_rank: int | None = None
    optimal_note: str | None = None
    # None until the character has been synced.
    progress: Progress | None = None
    # None when nothing is known to be in the way, but Jagex hasn't confirmed it either.
    eligible: bool | None = None
    eligibility_source: Source = "unknown"
    locked_reasons: list[str] = Field(default_factory=list)


# ------------------------------------------------------------------------------- loading


class _Catalogue(NamedTuple):
    quests: list[QuestSummary]
    checks: QuestChecks
    guides: dict[str, tuple[str, QuestRequirements]]


def load_catalogue(
    conn: sqlite3.Connection, ctx: AccountContext, *, separate_prerequisites: bool = False
) -> list[QuestSummary]:
    """Quests from the wiki catalogue, the saved guides and the character's own quest list.

    The last of these lives in ``workspace.db``, so there is something even without the others.
    """
    return _load_catalogue(conn, ctx, separate_prerequisites=separate_prerequisites).quests


def _load_catalogue(
    conn: sqlite3.Connection, ctx: AccountContext, *, separate_prerequisites: bool = False
) -> _Catalogue:
    needs = {
        row["quest_page"].casefold(): (
            row["quest_page"],
            QuestRequirements.model_validate_json(row["requirements_json"]),
        )
        for row in conn.execute(
            "SELECT quest_page, requirements_json FROM quest_quick_guides"
            " WHERE parser_version BETWEEN 1 AND ?",
            (PARSER_VERSION,),
        )
    }
    quests: dict[str, QuestSummary] = {}
    for row in conn.execute("SELECT * FROM quests WHERE removal_date IS NULL ORDER BY id"):
        quests.setdefault(row["page_name"].casefold(), _from_wiki(row))
    removed = conn.execute(
        "SELECT page_name, name, quest_id FROM quests WHERE removal_date IS NOT NULL"
    ).fetchall()
    removed_pages = {row["page_name"].casefold() for row in removed}
    for key, (page, _) in needs.items():
        if key not in quests and key not in removed_pages:
            quests[key] = QuestSummary(name=page, page=page)

    order = load_quest_order(conn)
    found = list(quests.values())
    jagex_says = _add_progress(found, ctx, removed, order)
    checks = QuestChecks(conn, ctx)
    ranked = {entry.quest_page.casefold(): entry for entry in order}
    for quest in found:
        page = quest.page.casefold()
        if entry := ranked.get(page):
            quest.optimal_rank, quest.optimal_note = entry.rank, entry.note or None
            quest.length = entry.length
            quest.qp = quest.qp if entry.qp is None else entry.qp
        requirements = needs[page][1] if page in needs else None
        if requirements:
            quest.has_guide = True
            quest.length = quest.length or requirements.length or None
            quest.difficulty = quest.difficulty or requirements.difficulty or None
            if quest.is_members is None:
                quest.is_members = requirements.is_members
        quest.eligible, quest.eligibility_source, quest.locked_reasons = judge(
            ctx,
            is_members=quest.is_members,
            progress=quest.progress,
            jagex_says=jagex_says.get(page),
            needs=requirements,
            prerequisites=checks.direct(quest.page),
            separate_prerequisites=separate_prerequisites,
        )
    return _Catalogue(found, checks, needs)


class QuestPath(NamedTuple):
    target: QuestSummary
    direct: list[Requirement]
    remaining: list[QuestSummary]
    partial: set[str]
    skills: dict[str, Requirement]
    alternatives: list[str]


def load_quest_path(conn: sqlite3.Connection, ctx: AccountContext, title: str) -> QuestPath | None:
    """Share the catalogue's progress and cached requirements across the whole path."""
    quests, checks, guides = _load_catalogue(conn, ctx)
    by_page = {q.page.casefold(): q for q in quests}
    by_name = {quest_key(name): q for q in quests for name in (q.name, q.page)}
    target = by_page.get(title.casefold()) or by_name.get(quest_key(title))
    if not target:
        return None
    remaining = []
    seen = {quest_key(target.page)}
    if target.progress != "COMPLETED":
        completed = {key for key, q in by_name.items() if q.progress == "COMPLETED"}
        for page in checks.graph.chain(target.page, skip=completed):
            quest = by_page.get(page.casefold()) or by_name.get(quest_key(page))
            if not quest:
                quest = QuestSummary(name=page, page=page)
            key = quest_key(quest.page)
            if quest.progress != "COMPLETED" and key not in seen:
                seen.add(key)
                remaining.append(quest)

    partial: set[str] = set()
    full: set[str] = set()
    skills: dict[str, Requirement] = {}
    alternatives = []
    # Prefer the target on ties. Its own requirements already appear on its card.
    for quest in (target, *remaining):
        for entry in checks.graph.direct(quest.page):
            if entry.kind == "partial_quest":
                partial.add(quest_key(entry.target))
            elif entry.kind == "quest":
                full.add(quest_key(entry.target))
        if not quest.has_guide:
            continue
        requirements, _ = skill_checks(ctx, guides[quest.page.casefold()][1])
        for check in requirements:
            skill = canonical_skill(check.skill or "")
            if not skill or not check.level or check.label != f"{check.level} {check.skill}":
                # The wiki also puts quest points and alternative routes in the skill list.
                alternatives.append(check.label)
                continue
            previous = skills.get(skill)
            if previous is None or check.level > (previous.level or 0):
                skills[skill] = check.model_copy(update={"quest": quest.page})
    return QuestPath(
        target, checks.direct(target.page), remaining, partial - full, skills, alternatives
    )


def _from_wiki(row: sqlite3.Row) -> QuestSummary:
    return QuestSummary(
        name=row["name"],
        page=row["page_name"],
        quest_id=row["quest_id"],
        quest_type=row["quest_type"] if row["quest_type"] in get_args(QuestType) else None,
        subquest_of=_named(row["subquest_of"]),
        difficulty=_named(row["official_difficulty"]),
        series=_named(row["official_series"]),
        nth_in_series=_named(row["official_nth_in_series"]),
        start_area=_named(row["start_area"]),
        official_age=_named(row["official_age"]),
        official_timeline=_named(row["official_timeline"]),
        release_date=_named(row["release_date"]),
        is_members=row["is_members_only"],
    )


def _named(text: str | None) -> str | None:
    """The wiki writes "None" where there is none."""
    return text if text and text.strip().casefold() != "none" else None


def _add_progress(
    quests: list[QuestSummary],
    ctx: AccountContext,
    removed: list[sqlite3.Row],
    order: list[QuestOrderEntry],
) -> dict[str, bool | None]:
    """Fill in what Jagex says about each quest, adding those that only Jagex knows of.

    By id first, since the two don't always agree on a name. Returns Jagex's verdicts by page.
    """
    by_id = {quest.quest_id: quest for quest in quests if quest.quest_id is not None}
    by_name = {quest_key(quest.name): quest for quest in quests}
    removed_ids = {row["quest_id"] for row in removed} - by_id.keys()
    removed_names = {quest_key(row["name"]) for row in removed}
    pages = {quest_key(entry.quest_page): entry.quest_page for entry in order}
    verdicts: dict[str, bool | None] = {}

    # Those with a known id go first, so that a namesake can't take their place.
    listed = sorted((ctx.account.quests or {}).values(), key=lambda p: p.quest_id not in by_id)
    for progress in listed:
        # Jagex goes on listing some quests that can't be played any more. Their ids are checked
        # before any names, as that may be shared with the quest that came in their place.
        if progress.quest_id in removed_ids:
            continue
        name = quest_key(progress.title)
        quest = by_id.get(progress.quest_id) or by_name.get(name)
        if quest is None:
            if name in removed_names:
                continue
            quest = QuestSummary(
                name=progress.title,
                page=pages.get(name, progress.title),
                quest_id=progress.quest_id,
            )
            by_name[name] = quest
            quests.append(quest)
        elif quest.progress is not None:
            continue
        quest.progress, quest.qp = progress.status, progress.qp
        verdicts[quest.page.casefold()] = progress.eligible
    return verdicts


# ------------------------------------------------------------------------------- sorting


def sort_quests(
    quests: Iterable[QuestSummary], sort: Sort = "optimal", *, is_descending: bool = False
) -> list[QuestSummary]:
    """Quests that lack what is sorted by come last either way. Ties are in optimal order."""
    ordered = sorted(quests, key=_optimal_key)
    value = _SORT_VALUES[sort]
    known = [quest for quest in ordered if value(quest) is not None]
    unknown = [quest for quest in ordered if value(quest) is None]
    return sorted(known, key=value, reverse=is_descending) + unknown


def _optimal_key(quest: QuestSummary) -> tuple[bool, int, str]:
    return quest.optimal_rank is None, quest.optimal_rank or 999_999, quest.name.casefold()


def _status(quest: QuestSummary) -> int:
    match quest.progress, quest.eligible:
        case "STARTED", _:
            return 0
        case "COMPLETED", _:
            return 4
        case _, True:
            return 1
        case _, False:
            return 3
        case _:
            return 2


def _position(value: str | None, among: tuple[str, ...]) -> int | None:
    return among.index(value) if value in among else None


def _series(quest: QuestSummary) -> tuple[str, int] | None:
    nth = quest.nth_in_series or ""
    return (quest.series.casefold(), int(nth) if nth.isdecimal() else 999) if quest.series else None


def _released(quest: QuestSummary) -> date | None:
    try:
        return datetime.strptime(quest.release_date or "", "%d %B %Y").date()
    except ValueError:
        return None


_SORT_VALUES: dict[Sort, Callable[[QuestSummary], Any]] = {
    "optimal": lambda quest: quest.optimal_rank,
    "status": _status,
    "name": lambda quest: normalise_name(quest.name),
    "difficulty": lambda quest: _position(quest.difficulty, DIFFICULTIES),
    "series": _series,
    "timeline": lambda quest: _position(quest.official_timeline, TIMELINE),
    "qp": lambda quest: quest.qp,
    "release": _released,
}
