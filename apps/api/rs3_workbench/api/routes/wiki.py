"""Reading the wiki inside the app."""

from typing import Annotated

from fastapi import APIRouter, Query

from rs3_workbench.adapters.wiki_html import page_title
from rs3_workbench.api.routes import ServicesDep
from rs3_workbench.sync.incremental import WikiArticle

router = APIRouter(prefix="/wiki", tags=["wiki"])


@router.get("/page")
async def page(
    services: ServicesDep, title: Annotated[str, Query(min_length=1, max_length=200)]
) -> WikiArticle:
    """An article, by its title or its address on runescape.wiki. The HTML is sanitised."""
    return await services.sync.read_article(page_title(title))
