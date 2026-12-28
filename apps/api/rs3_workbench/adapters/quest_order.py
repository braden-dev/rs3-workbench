"""The wiki's recommended quest order, read from the table in its progression guide."""

import re
from hashlib import sha256

from pydantic import BaseModel, Field

from rs3_workbench.adapters import wikitext
from rs3_workbench.adapters.wiki_pages import PageSource

# "Quests/Strategy" redirects here.
OPTIMAL_ORDER_PAGE = "Quests/Progression guide"
OPTIMAL = "optimal"
# Bump when parsing changes enough that the saved order should be rebuilt.
ORDER_PARSER_VERSION = 1
# No quest gives more than a handful. Anything beyond this is a typing error or vandalism.
MAX_QUEST_POINTS = 100

# The page's own mark for the table of quests, in case it ever has another.
_TABLE_START = re.compile(r"^\{\|.*\boqg\b.*$", re.MULTILINE | re.IGNORECASE)
_TABLE_END = re.compile(r"^\|\}(?!\})", re.MULTILINE)
_ROW_START = re.compile(r"^\|-", re.MULTILINE)
_NUMBERED = re.compile(r"\s*(\d+)\s*=(.*)", re.DOTALL)
# {{sc|Farming}} draws the skill's icon, which its name often follows as a link. {{sc|Skill}} is
# the icon for experience in general.
_SKILL_ICON = re.compile(r"\{\{\s*sc\s*\|\s*([^{}|]+?)\s*\}\}(\s*\[\[\s*\1\s*\]\])?", re.IGNORECASE)


class QuestOrderEntry(BaseModel):
    rank: int
    quest_page: str
    length: str | None = None
    # None where the guide says that it doesn't apply, as for miniquests.
    qp: int | None = None
    note: str = ""


class QuestOrder(BaseModel):
    track: str = OPTIMAL
    page_name: str
    page_id: int
    revid: int
    content_hash: str
    parser_version: int = ORDER_PARSER_VERSION
    entries: list[QuestOrderEntry] = Field(default_factory=list)


def parse_quest_order(source: PageSource) -> QuestOrder:
    """Quests in the order of the table.

    A quest is recognised by the ``{{QuestIcon|<page>}}`` that its first cell starts with. The
    rows' own ``data-rowid`` is no use: people forget to close the quotes. Whatever else is in
    the table, such as training and achievements, is skipped and takes up no rank, even if one
    of its other cells has such an icon.
    """
    entries: dict[str, QuestOrderEntry] = {}
    # Row by row, so that unbalanced braces spoil no more than the one they are in.
    for row in _rows(wikitext.strip_comments(source.text)):
        # What comes before the first cell are the row's own attributes.
        _, *cells = [cell.strip() for cell in wikitext.split_top_level(row, "\n|")]
        quest, note, length, points, *_ = [*cells, "", "", "", ""]
        page = _quest_page(quest)
        if page is None or page.casefold() in entries:
            continue
        entries[page.casefold()] = QuestOrderEntry(
            rank=len(entries) + 1,
            quest_page=page,
            length=wikitext.plain_text(length) or None,
            qp=_quest_points(points),
            note=_note(note),
        )
    return QuestOrder(
        page_name=source.title,
        page_id=source.page_id,
        revid=source.revid,
        content_hash=sha256(source.text.encode()).hexdigest(),
        entries=list(entries.values()),
    )


def _rows(text: str) -> list[str]:
    start = _TABLE_START.search(text)
    if start is None:
        return []
    table = _TABLE_END.split(text[start.end() :], maxsplit=1)[0]
    return _ROW_START.split(table)[1:]


def _quest_page(cell: str) -> str | None:
    start, _, template = next(wikitext.iter_templates(cell), (0, 0, None))
    if template is None or start != 0 or template.key != "questicon":
        return None
    return wikitext.page_title(_first_argument(template)) or None


def _quest_points(cell: str) -> int | None:
    template = wikitext.find_template(cell, "Optimal Quest/qp")
    value = _first_argument(template) if template else ""
    # Its length first: Python refuses to read a number of thousands of digits.
    points = int(value) if re.fullmatch(r"[0-9]{1,3}", value) else None
    return points if points is not None and points <= MAX_QUEST_POINTS else None


def _first_argument(template: wikitext.Template) -> str:
    """``{{Name|value}}`` and ``{{Name|1=value}}`` are the same thing. The last one counts."""
    found, position = "", 0
    for argument in template.positional:
        if numbered := _NUMBERED.match(argument):
            number, value = numbered[1].lstrip("0"), numbered[2]
        else:
            position += 1
            number, value = str(position), argument
        if number == "1":
            found = value.strip()
    return found


def _note(cell: str) -> str:
    def name(icon: re.Match[str]) -> str:
        return " XP " if icon[1].casefold() == "skill" else f" {icon[1]} "

    note = wikitext.plain_text(_SKILL_ICON.sub(name, cell))
    return re.sub(r"\bXP (?=XP\b|experience\b)", "", note)
