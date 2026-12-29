"""Reading the wiki inside the app."""

from typing import Annotated

from fastapi import APIRouter, Query

from rs3_workbench.adapters.wiki_html import page_title, wiki_url
from rs3_workbench.adapters.wiki_pages import MAX_SEARCH_HITS, SearchHit
from rs3_workbench.api.routes import ServicesDep
from rs3_workbench.sync.incremental import WikiArticle

router = APIRouter(prefix="/wiki", tags=["wiki"])


@router.get("/page")
async def page(
    services: ServicesDep, title: Annotated[str, Query(min_length=1, max_length=200)]
) -> WikiArticle:
    """An article, by its title or its address on runescape.wiki. The HTML is sanitised."""
    return await services.sync.read_article(page_title(title))


class WikiSearchResult(SearchHit):
    url: str


@router.get("/search")
async def search(
    services: ServicesDep,
    q: Annotated[str, Query(min_length=1, max_length=120, pattern=r"\S")],
    limit: Annotated[int, Query(ge=1, le=12)] = MAX_SEARCH_HITS,
) -> list[WikiSearchResult]:
    """Search article text. A failed wiki request remains distinct from no matches."""
    hits = await services.sync.search(q.strip(), limit)
    return [
        WikiSearchResult(title=hit.title, snippet=hit.snippet, url=wiki_url(hit.title))
        for hit in hits
    ]
