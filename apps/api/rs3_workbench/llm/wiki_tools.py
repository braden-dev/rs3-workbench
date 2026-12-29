"""Tools that read the wiki: finding pages, where something is, and what a page says about it.

All but the search answer from what is saved here if they can, and ask the wiki itself if they
can't. That is slow, so there may only be so many requests for one question, whatever comes of
them (``ToolContext.count_wiki_request``). After that, even an old copy will do. A page that was
read is saved, so its sections can be read one after another without asking again.
"""

import asyncio
from collections.abc import Awaitable

from pydantic import Field

from rs3_workbench.adapters.wiki_html import MAX_TITLE_CHARS, clip, page_title, wiki_url
from rs3_workbench.adapters.wiki_pages import SearchHit, WikiSection
from rs3_workbench.adapters.wiki_text import (
    MAX_HEADINGS_CHARS,
    MAX_LEAD_CHARS,
    MAX_SECTION_CHARS,
    find_section,
    is_introduction,
    read_introduction,
    read_section,
    size_of,
    take,
)
from rs3_workbench.core.places import PlaceCard, PlaceResolver
from rs3_workbench.core.travel import TravelOption
from rs3_workbench.errors import NotFoundError, UpstreamError
from rs3_workbench.llm.core_tools import describe_travel
from rs3_workbench.llm.tool_registry import EvidenceCard, Tool, ToolArgs, ToolContext, ToolRegistry
from rs3_workbench.llm.ui_data import PlaceData, WikiData
from rs3_workbench.sync.incremental import WikiArticle, WikiSync

# The player is waiting, and so is the model.
WIKI_TIMEOUT_S = 20.0
TRAVEL_SHOWN = 3
# What the player sees of a page. The model is shown more; see ``wiki_text.py``.
MAX_SUMMARY_CHARS = 300
MAX_SECTIONS = 20
MAX_PARTS = 40
MAX_HEADING_CHARS = 120
# Before the title of a card, for its number.
_ROOM_FOR_ID = 8
SEARCH_INSTEAD = "Look for the right title with search_wiki"


class WordsArgs(ToolArgs):
    query: str = Field(
        min_length=1, max_length=200, description="A few keywords, such as a place and a topic"
    )


class PageArgs(ToolArgs):
    title: str = Field(min_length=1, max_length=200, description="As the wiki calls it")


class SectionArgs(PageArgs):
    section: str = Field(
        min_length=1, max_length=200, description='A heading on that page, or "intro"'
    )


def register_wiki_tools(registry: ToolRegistry, places: PlaceResolver, sync: WikiSync) -> None:
    async def locate_place(ctx: ToolContext, args: PageArgs) -> list[EvidenceCard]:
        title, account = page_title(args.title), ctx.account.account
        return [place_card(await _read(ctx, places.resolve(title, account)))]

    async def search_wiki(ctx: ToolContext, args: WordsArgs) -> list[EvidenceCard]:
        query = " ".join(args.query.split())
        return [search_card(query, await _read(ctx, sync.search(query)))]

    async def read_wiki_summary(ctx: ToolContext, args: PageArgs) -> list[EvidenceCard]:
        article = await _read(ctx, sync.read_article(page_title(args.title)))
        return [await asyncio.to_thread(wiki_card, article)]

    async def read_wiki_section(ctx: ToolContext, args: SectionArgs) -> list[EvidenceCard]:
        article = await _read(ctx, sync.read_article(page_title(args.title)))
        return [await asyncio.to_thread(section_card, article, args.section)]

    registry.add_tool(
        Tool(
            "locate_place",
            "Find where a place, person, shop or quest start is, and this character's best way "
            "there. The player is shown it on a map.",
            PageArgs,
            locate_place,
            progress="Locating {title}",
        )
    )
    registry.add_tool(
        Tool(
            "search_wiki",
            "Search the text of the RuneScape Wiki. Gives the exact titles of the pages that fit "
            "best, each with a line from it. Use it first when you aren't sure what a page is "
            "called, or when a page turned out to be about something else.",
            WordsArgs,
            search_wiki,
            progress="Searching the wiki for {query}",
        )
    )
    registry.add_tool(
        Tool(
            "read_wiki_summary",
            "Read how the RuneScape Wiki's page on something begins, and what sections it has. "
            "For what the other tools don't cover, such as a boss, a skill, a place or some lore.",
            PageArgs,
            read_wiki_summary,
            progress="Reading the wiki on {title}",
        )
    )
    registry.add_tool(
        Tool(
            "read_wiki_section",
            "Read one section of a RuneScape Wiki page in full, with its lists and tables, such "
            "as Access, Getting there, Requirements, Overview or Walkthrough. Costs nothing on a "
            "page that you have already read.",
            SectionArgs,
            read_wiki_section,
            progress="Reading {section} on {title}",
        )
    )


async def _read[T: PlaceCard | WikiArticle | list[SearchHit]](
    ctx: ToolContext, page: Awaitable[T]
) -> T:
    try:
        async with asyncio.timeout(WIKI_TIMEOUT_S):
            return await page
    except TimeoutError:
        ctx.wiki_requests_left = 0  # don't keep the player waiting for the same thing twice
        raise UpstreamError("The wiki didn't answer in time") from None
    except NotFoundError as exc:
        raise NotFoundError(f"{exc.message}. {SEARCH_INSTEAD}") from exc


def place_card(place: PlaceCard) -> EvidenceCard:
    name = clip(place.title, MAX_TITLE_CHARS)
    if place.kind == "not_found":
        what = place.summary or f"The wiki has no page called “{name}”"
        raise NotFoundError(f"{what.rstrip('.')}. {SEARCH_INSTEAD}")
    if place.kind == "disambiguation":
        return EvidenceCard(
            kind="search",
            title=f"“{name}” can be any of these",
            facts=[
                ": ".join(filter(None, (clip(choice.title, MAX_TITLE_CHARS), choice.description)))
                for choice in place.choices
            ],
            url=place.url,
        )
    facts = [place.summary] if place.summary else []
    if place.location_text:
        facts.append(f"Location: {place.location_text}")
    if spot := next(iter(place.spots), None):
        # Without a caption on the map, this is the title again.
        spot = spot.model_copy(update={"label": clip(spot.label, MAX_TITLE_CHARS)})
        facts.append(f"On the map: {spot.label}, {spot.map_name}")
    facts += [f"Getting there: {_describe_way(option)}" for option in place.travel[:TRAVEL_SHOWN]]
    if not (place.location_text or place.spots):
        facts.append("The wiki doesn't say where this is")
    return EvidenceCard(
        kind="place",
        title=f"Where to find {name}",
        subject=place.page,
        facts=facts,
        url=place.url,
        ui_data=PlaceData(
            title=name,
            page=place.page,
            url=place.url,
            summary=place.summary,
            location_text=place.location_text,
            image_url=place.image_url,
            image_large_url=place.image_large_url,
            image_alt=place.image_alt,
            map_version=place.map_version,
            spot=spot,
            travel=next(iter(place.travel), None),
        ),
    )


def _describe_way(option: TravelOption) -> str:
    text = describe_travel(option)
    if option.direction == "here":
        return f"{text}. It is right there"
    if option.distance_tiles is None or option.direction is None:
        return text
    return f"{text}. From there {option.distance_tiles} tiles {option.direction}"


def search_card(query: str, hits: list[SearchHit]) -> EvidenceCard:
    return EvidenceCard(
        kind="search",
        title=f"Wiki search: {query}",
        facts=[f"{hit.title} — {hit.snippet}" if hit.snippet else hit.title for hit in hits]
        or ["The wiki has nothing for these words. Try fewer or other ones"],
    )


def wiki_card(article: WikiArticle) -> EvidenceCard:
    name, contents = clip(article.title, MAX_TITLE_CHARS), _contents(article.sections)
    title = f"Wiki: {name}"
    room = MAX_LEAD_CHARS - _ROOM_FOR_ID - size_of([title, *contents])
    introduction = read_introduction(article.html, room)
    return EvidenceCard(
        kind="wiki",
        title=title,
        subject=article.page,
        facts=[*(introduction.lines or ["The page has no introduction"]), *contents],
        url=article.url,
        ui_data=WikiData(
            title=name,
            page=article.page,
            url=article.url,
            summary=clip(introduction.summary, MAX_SUMMARY_CHARS),
            sections=_main_sections(article.sections),
        ),
    )


def section_card(article: WikiArticle, wanted: str) -> EvidenceCard:
    if is_introduction(article.sections, wanted):
        return wiki_card(article)
    found = find_section(article.sections, wanted)
    if len(found) > 1:
        return _which_section_card(article, found)
    section, name = next(iter(found), None), clip(article.title, MAX_TITLE_CHARS)
    title = f"{name} — {clip(section.line, MAX_HEADING_CHARS)}" if section else ""
    room = MAX_SECTION_CHARS - _ROOM_FOR_ID - size_of([f"Wiki: {title}"])
    text = read_section(article.html, section, room) if section else None
    if section is None or text is None:
        # Without what was asked for, which is the model's own words and no fact.
        contents = _contents(article.sections) or ["It isn't divided into sections"]
        return EvidenceCard(
            kind="wiki",
            title=f"Wiki: {name} — no such section",
            subject=article.page,
            facts=["The page has no section of that name. Pick one that it has", *contents],
            url=article.url,
        )
    facts = text.lines or ["There is no text in this section"]
    if text.goes_on:
        facts = [*facts, text.goes_on]
    url = wiki_url(article.page, section.anchor)
    return EvidenceCard(
        kind="wiki",
        title=f"Wiki: {title}",
        subject=article.page,
        facts=facts,
        url=url,
        ui_data=WikiData(
            title=title,
            page=article.page,
            url=url,
            summary=clip(next(iter(text.lines), ""), MAX_SUMMARY_CHARS),
        ),
    )


def _which_section_card(article: WikiArticle, found: list[WikiSection]) -> EvidenceCard:
    """For a name that several sections go by. Picking one could be picking the wrong one."""
    lines = []
    for section in found:
        name = clip(_with_those_above(article.sections, section), MAX_HEADING_CHARS)
        lines.append(f"{name} [section #{section.anchor}]")
    kept, is_cut = take(lines, MAX_SECTION_CHARS - 450)  # for the title and the other lines
    # Half an anchor leads nowhere.
    kept = [line for line in kept if line in lines]
    more = ["There are others. Ask for more of the name"] if is_cut else []
    return EvidenceCard(
        kind="search",
        title=f"Which section of {clip(article.title, MAX_TITLE_CHARS)}?",
        facts=[
            "Several sections go by that name. Read the right one by what is after “section”",
            *kept,
            *more,
        ],
        url=article.url,
    )


def _with_those_above(sections: list[WikiSection], section: WikiSection) -> str:
    """ "West / Access": its heading after those that it is under."""
    names, level = [section.line], section.level
    for above in reversed(sections[: sections.index(section)]):
        if above.level < level:
            names.append(above.line)
            level = above.level
    return " / ".join(reversed(names))


def _main_sections(sections: list[WikiSection]) -> list[str]:
    return [section.line for section in sections if section.level <= 2][:MAX_SECTIONS]


def _contents(sections: list[WikiSection]) -> list[str]:
    """The headings of a page, and below them those of its larger sections, as far as they fit."""
    facts = []
    if main := _main_sections(sections):
        facts.append(f"Sections: {', '.join(main)}")
    parts: dict[str, list[str]] = {}
    above = ""
    for section in [s for s in sections if s.line][: MAX_SECTIONS + MAX_PARTS]:
        if section.level <= 2:
            above = section.line
        elif above:
            parts.setdefault(above, []).append(section.line)
    facts += [f"Parts of {name}: {', '.join(names)}" for name, names in parts.items()]
    return take(facts, MAX_HEADINGS_CHARS)[0]
