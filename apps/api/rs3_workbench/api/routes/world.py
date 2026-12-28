"""Health, installed modules, World Pulse, and search and travel across all modules."""

from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel

from rs3_workbench import __version__
from rs3_workbench.api.deps import AccountDep
from rs3_workbench.api.routes import ServicesDep
from rs3_workbench.config import DeploymentMode
from rs3_workbench.core.entities import EntityMatch
from rs3_workbench.core.maps import MAX_MAP_ID, SURFACE, WORLD
from rs3_workbench.core.travel import TravelOption, TravelUnlock
from rs3_workbench.modules.base import PulseCard, RequestContext
from rs3_workbench.web_build import web_build

router = APIRouter(tags=["world"])
# With ``releases``, the only routes that need no principal.
public_router = APIRouter(tags=["world"])


class Health(BaseModel):
    status: str
    version: str
    # Of the web client that is served here. "dev" if there is none.
    web_build: str
    mode: DeploymentMode
    # False just means nothing has been synced or seeded yet; runs still work.
    has_knowledge: bool


class ModuleInfo(BaseModel):
    module_id: str
    display_name: str
    description: str


@public_router.get("/health")
def health(services: ServicesDep) -> Health:
    with services.workspace.read() as conn:
        conn.execute("SELECT 1 FROM accounts LIMIT 1")
    with services.knowledge.read() as conn:
        has_items = conn.execute("SELECT 1 FROM items LIMIT 1").fetchone() is not None
    return Health(
        status="ok",
        version=__version__,
        web_build=web_build(services.settings.web_dist_dir),
        mode=services.settings.mode,
        has_knowledge=has_items,
    )


@router.get("/modules")
def modules(services: ServicesDep) -> list[ModuleInfo]:
    return [
        ModuleInfo(
            module_id=module.module_id,
            display_name=module.display_name,
            description=module.description,
        )
        for module in services.modules
    ]


@router.get("/pulse")
async def pulse(services: ServicesDep, ctx: AccountDep) -> list[PulseCard]:
    request = RequestContext(account=ctx, now=services.clock())
    cards = []
    for module in services.modules:
        await module.refresh()
        cards += module.get_pulse_cards(request)
    return cards


@router.get("/search")
def search(services: ServicesDep, q: Annotated[str, Query(max_length=100)]) -> list[EntityMatch]:
    return services.entities.search(q)


@router.get("/travel")
def travel(
    services: ServicesDep, ctx: AccountDep, q: Annotated[str, Query(max_length=100)]
) -> list[TravelOption]:
    """Teleports near a place, or by name."""
    return services.travel.search(q, ctx.account)


@router.get("/travel/for-text")
def travel_for_text(
    services: ServicesDep, ctx: AccountDep, text: Annotated[str, Query(max_length=2000)]
) -> list[TravelOption]:
    """Teleports for the places a sentence, such as a quest step, mentions."""
    return services.travel.for_text(text, ctx.account)


@router.get("/travel/unlocks")
def travel_unlocks(services: ServicesDep, ctx: AccountDep) -> list[TravelUnlock]:
    """Lodestones and travel items that only the player can say they have. Jagex doesn't."""
    return services.travel.unlocks(ctx.account)


Square = Annotated[float, Query(ge=0, le=20_000, allow_inf_nan=False)]


@router.get("/travel/near")
def travel_near(
    services: ServicesDep,
    ctx: AccountDep,
    x: Square,
    y: Square,
    plane: Annotated[int, Query(ge=0, le=3)] = 0,
    map_id: Annotated[int, Query(ge=WORLD, le=MAX_MAP_ID)] = SURFACE,
    text: Annotated[str, Query(max_length=1000)] = "",
) -> list[TravelOption]:
    """Teleports that lead near a square on one of the wiki's maps. What ``text`` mentions is
    for where none can be measured, such as underground."""
    return services.travel.for_spot(ctx.account, x, y, plane, map_id, text)
