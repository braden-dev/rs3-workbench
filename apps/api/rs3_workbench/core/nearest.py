"""The best way to get to where something is, by what has been downloaded already.

Nothing here asks the wiki: it is for lists of a dozen places at once. Where the map has no
position on record, the names of the place and of what it is a part of have to do.
"""

import sqlite3
from dataclasses import dataclass

from pydantic import Field

from rs3_workbench.clock import Clock
from rs3_workbench.core.accounts import Account
from rs3_workbench.core.maps import SURFACE, Coords, is_on_grid
from rs3_workbench.core.regions import Regions
from rs3_workbench.core.requirements import Status
from rs3_workbench.core.travel import Availability, Direction, TravelOption, TravelResolver
from rs3_workbench.core.view import View
from rs3_workbench.db.places import PlaceShelf

_STATUS: dict[Availability, Status] = {
    "available": Status.MET,
    "unknown": Status.UNKNOWN,
    "locked": Status.UNMET,
}


class RouteTravel(View):
    """The teleport that leads nearest to where a route starts."""

    name: str
    # Whether this account has it.
    status: Status
    destination: str
    # From where one lands to the place, in a straight line. None if only the names match.
    distance_tiles: int | None = None
    direction: Direction | None = None
    wiki_url: str
    # What this account lacks for it, or may lack.
    requirements: list[str] = Field(default_factory=list)
    # The page of the place itself, to look at on the map.
    place: str | None = None


@dataclass(frozen=True)
class Whereabouts:
    """Where to go for a route, as far as it is on record."""

    text: str
    page: str | None = None
    # Pages that may have been looked at before, and then have a position.
    subjects: tuple[str, ...] = ()
    x: float | None = None
    y: float | None = None
    plane: int = 0
    map_id: int = SURFACE

    @property
    def coords(self) -> Coords | None:
        """None without a pin that can be used. The names of the place then have to do."""
        if self.x is None or self.y is None or not is_on_grid(self.x, self.y):
            return None
        return Coords(x=self.x, y=self.y, plane=self.plane, map_id=self.map_id)


class NearestTravel:
    """For one account, and for the length of one connection."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        account: Account,
        travel: TravelResolver,
        regions: Regions,
        clock: Clock,
    ) -> None:
        self._conn = conn
        self._account = account
        self._travel = travel.preloaded()
        self._regions = regions
        self._places = PlaceShelf(clock)

    def to(self, where: Whereabouts) -> RouteTravel | None:
        option = self._find(where)
        if option is None:
            return None
        return RouteTravel(
            name=option.name,
            status=_STATUS[option.availability],
            destination=option.destination,
            distance_tiles=option.distance_tiles,
            direction=option.direction,
            wiki_url=option.url,
            requirements=[r.label for r in option.requirements if r.status is not Status.MET],
            place=where.page or (where.subjects[0] if where.subjects else None),
        )

    def _find(self, where: Whereabouts) -> TravelOption | None:
        spot = where.coords or self._on_record([*where.subjects, where.page])
        if spot:
            found = self._travel.for_spot(
                self._account, spot.x, spot.y, spot.plane, spot.map_id, where.text, limit=1
            )
            if found:
                return found[0]
        names = [where.page, where.text]
        if where.page:
            names += [row["parent_page"] for row in self._regions.around(where.page)]
        for name in filter(None, names):
            if found := self._travel.search(name, self._account, limit=1):
                return found[0]
        return None

    def _on_record(self, pages: list[str | None]) -> Coords | None:
        for page in filter(None, pages):
            saved = self._places.load(self._conn, page)
            if saved and saved.page.kind == "place" and saved.page.spots:
                return saved.page.spots[0].coords
        return None
