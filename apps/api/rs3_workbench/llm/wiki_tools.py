"""Tools that read the wiki: where something is, and what a page says about it.

Both answer from what is saved here if they can, and ask the wiki itself if they can't. That is
slow, so there may only be so many requests for one question, whatever comes of them
(``ToolContext.count_wiki_request``). After that, even an old copy will do.
"""

import asyncio
from collections.abc import Awaitable

from pydantic import Field

from rs3_workbench.adapters.wiki_html import page_title
from rs3_workbench.adapters.wiki_places import introduction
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
MAX_PARAGRAPHS = 3
MAX_PARAGRAPH_CHARS = 600
MAX_SECTIONS = 20


class PageArgs(ToolArgs):
    title: str = Field(min_length=1, max_length=200, description="As the wiki calls it")


def register_wiki_tools(registry: ToolRegistry, places: PlaceResolver, sync: WikiSync) -> None:
    async def locate_place(ctx: ToolContext, args: PageArgs) -> list[EvidenceCard]:
        title, account = page_title(args.title), ctx.account.account
        return [place_card(await _read(ctx, places.resolve(title, account)))]

    async def read_wiki_summary(ctx: ToolContext, args: PageArgs) -> list[EvidenceCard]:
        title = page_title(args.title)
        article = await _read(ctx, sync.read_article(title))
        return [await asyncio.to_thread(wiki_card, article)]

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
            "read_wiki_summary",
            "Read how the RuneScape Wiki's page on something begins, and what sections it has. "
            "For what the other tools don't cover, such as a boss, a skill or some lore.",
            PageArgs,
            read_wiki_summary,
            progress="Reading the wiki on {title}",
        )
    )


async def _read[T: PlaceCard | WikiArticle](ctx: ToolContext, page: Awaitable[T]) -> T:
    try:
        async with asyncio.timeout(WIKI_TIMEOUT_S):
            return await page
    except TimeoutError:
        ctx.wiki_requests_left = 0  # don't keep the player waiting for the same thing twice
        raise UpstreamError("The wiki didn't answer in time") from None


def place_card(place: PlaceCard) -> EvidenceCard:
    if place.kind == "not_found":
        raise NotFoundError(place.summary or f"The wiki has no page called “{place.title}”")
    if place.kind == "disambiguation":
        return EvidenceCard(
            kind="search",
            title=f"“{place.title}” can be any of these",
            facts=[
                f"{choice.title}: {choice.description}" if choice.description else choice.title
                for choice in place.choices
            ],
            url=place.url,
        )
    facts = [place.summary] if place.summary else []
    if place.location_text:
        facts.append(f"Location: {place.location_text}")
    if spot := next(iter(place.spots), None):
        facts.append(f"On the map: {spot.label}, {spot.map_name}")
    facts += [f"Getting there: {_describe_way(option)}" for option in place.travel[:TRAVEL_SHOWN]]
    if not (place.location_text or place.spots):
        facts.append("The wiki doesn't say where this is")
    return EvidenceCard(
        kind="place",
        title=f"Where to find {place.title}",
        subject=place.page,
        facts=facts,
        url=place.url,
        ui_data=PlaceData(
            title=place.title,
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


def wiki_card(article: WikiArticle) -> EvidenceCard:
    paragraphs = introduction(article.html, paragraphs=MAX_PARAGRAPHS, length=MAX_PARAGRAPH_CHARS)
    sections = [section.line for section in article.sections if section.level <= 2][:MAX_SECTIONS]
    facts = paragraphs or ["The page has no introduction"]
    if sections:
        facts = [*facts, f"Sections: {', '.join(sections)}"]
    return EvidenceCard(
        kind="wiki",
        title=f"Wiki: {article.title}",
        subject=article.page,
        facts=facts,
        url=article.url,
        ui_data=WikiData(
            title=article.title,
            page=article.page,
            url=article.url,
            summary=next(iter(paragraphs), ""),
            sections=sections,
        ),
    )
