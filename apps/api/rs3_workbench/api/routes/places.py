"""Where people, buildings, shops and rocks are."""

from typing import Annotated

from fastapi import APIRouter, Query

from rs3_workbench.adapters.wiki_html import page_title
from rs3_workbench.api.deps import AccountDep
from rs3_workbench.api.routes import ServicesDep
from rs3_workbench.core.places import PlaceCard

router = APIRouter(prefix="/places", tags=["places"])


@router.get("/resolve")
async def resolve(
    services: ServicesDep,
    ctx: AccountDep,
    title: Annotated[str, Query(min_length=1, max_length=200)],
) -> PlaceCard:
    """Where the subject of a wiki page is on the map, and this character's best ways there.

    Of what can't be found, or could be several pages, ``kind`` says so.
    """
    return await services.places.resolve(page_title(title), ctx.account)
