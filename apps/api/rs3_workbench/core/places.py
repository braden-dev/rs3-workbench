"""Where something is and how this character gets there, on one card."""

import asyncio

from pydantic import Field

from rs3_workbench.adapters.wiki_html import MAX_TITLE_CHARS, clip, wiki_url
from rs3_workbench.adapters.wiki_places import Spot, WikiPlace
from rs3_workbench.clock import Clock, iso
from rs3_workbench.core.accounts import Account
from rs3_workbench.core.maps import GameMaps
from rs3_workbench.core.travel import TravelOption, TravelResolver
from rs3_workbench.core.view import View
from rs3_workbench.db.connection import Database
from rs3_workbench.db.knowledge import is_removed_quest
from rs3_workbench.db.places import map_version
from rs3_workbench.errors import NotFoundError
from rs3_workbench.sync.incremental import WikiSync


class MapSpot(Spot, View):
    map_name: str


class PlaceCard(WikiPlace, View):
    url: str
    fetched_at: str
    from_cache: bool = False
    map_version: str
    # The first is the one to show, and the one that ``travel`` leads to.
    spots: list[MapSpot] = Field(default_factory=list)
    travel: list[TravelOption] = Field(default_factory=list)


class PlaceResolver:
    def __init__(
        self,
        knowledge: Database,
        sync: WikiSync,
        travel: TravelResolver,
        maps: GameMaps,
        clock: Clock,
    ) -> None:
        self._db = knowledge
        self._sync = sync
        self._travel = travel
        self._maps = maps
        self._clock = clock

    async def resolve(self, title: str, account: Account) -> PlaceCard:
        try:
            saved, from_cache = await self._sync.read_place(title)
        except NotFoundError:
            place, fetched_at, from_cache = _nothing(title), self._clock(), False
        else:
            place, fetched_at = saved.page, saved.fetched_at
        return await asyncio.to_thread(self._card, place, iso(fetched_at), from_cache, account)

    def _card(
        self, place: WikiPlace, fetched_at: str, from_cache: bool, account: Account
    ) -> PlaceCard:
        with self._db.read() as conn:
            version = map_version(conn)
            if place.kind == "place" and is_removed_quest(conn, place.page):
                name = clip(place.title, MAX_TITLE_CHARS)
                place = _nothing(place.page, f"{name} was removed from the game")
        return PlaceCard(
            **place.model_dump(exclude={"map_version", "spots"}),
            url=wiki_url(place.page),
            fetched_at=fetched_at,
            from_cache=from_cache,
            map_version=version,
            spots=[
                MapSpot(**spot.model_dump(), map_name=self._maps.name_at(spot.coords))
                for spot in place.spots
            ],
            travel=self._ways_to(place, account) if place.kind == "place" else [],
        )

    def _ways_to(self, place: WikiPlace, account: Account) -> list[TravelOption]:
        mentioned = [place.location_text, place.title]
        if not place.spots:
            return self._travel.for_text(". ".join(mentioned), account)
        spot = place.spots[0]
        mentioned += [spot.label, self._maps.name_at(spot.coords)]
        return self._travel.for_spot(
            account, spot.x, spot.y, spot.plane, spot.map_id, ". ".join(mentioned)
        )


def _nothing(title: str, summary: str = "") -> WikiPlace:
    return WikiPlace(title=title, page=title, kind="not_found", summary=summary)
