"""The wiki's maps of the game, and how squares on different ones relate.

The game is one large grid. The wiki cuts it into maps: the surface (28), Prifddinas (231), and
several hundred dungeons and other realms. A page can also show a piece of the uncut grid (-1).
Most maps number their squares as the grid does, so the same square can be found on several.
"""

import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

SURFACE = 28
WORLD = -1
PRIFDDINAS = 231
# There are some 800, counted up from 0. Whatever is above this isn't one of them.
MAX_MAP_ID = 99_999
# All of the game: what ``docs/maps.json`` has as the bounds of the uncut grid. No map, however it
# numbers its squares, has any beyond that.
GRID = (0, 0, 6400, 12800)

# Of the grid, what the surface map shows where it is: west, south, east, north. Its bounds say
# more than that, since it has other pieces of the grid drawn in where there is only sea.
_MAINLAND = (1856, 2432, 4864, 4160)
# One of those pieces is Anachronia, moved by this much. Checked against its lodestone, which the
# wiki has at 5430, 2338 on the grid and at 3894, 4258 on the surface map.
_ANACHRONIA = (5120, 1984, 5888, 2624)
_ANACHRONIA_MOVED = (-1536, 1920)


class Coords(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    x: float
    y: float
    # The floor. 0 is the ground, mostly.
    plane: int = Field(default=0, ge=0, le=3)
    map_id: int = Field(default=SURFACE, ge=WORLD, le=MAX_MAP_ID)


class MapInfo(BaseModel):
    name: str
    # South-west and north-east corner.
    bounds: tuple[tuple[int, int], tuple[int, int]]

    @property
    def area(self) -> int:
        (west, south), (east, north) = self.bounds
        return (east - west) * (north - south)

    def contains(self, x: float, y: float) -> bool:
        return _is_in((*self.bounds[0], *self.bounds[1]), x, y)


class GameMaps:
    def __init__(self, maps: dict[int, MapInfo] | None = None) -> None:
        self._maps = maps or {}
        pieces = [(i, m) for i, m in self._maps.items() if i not in {SURFACE, WORLD, PRIFDDINAS}]
        self._smallest_first = sorted(pieces, key=lambda pair: pair[1].area)

    @classmethod
    def read(cls, path: Path) -> "GameMaps":
        entries = json.loads(path.read_text("utf-8"))
        return cls({int(key): MapInfo.model_validate(entry) for key, entry in entries.items()})

    def name(self, map_id: int) -> str:
        known = self._maps.get(map_id)
        return known.name if known else f"Map {map_id}"

    def name_at(self, at: Coords) -> str:
        """What the map is called or, of the uncut grid, the one that this part of it is on."""
        return self.name(self.settle(at).map_id)

    def settle(self, at: Coords) -> Coords:
        """The same square on the map that it belongs to. Two that end up on the same map can be
        walked between, or at least measured."""
        if at.map_id == PRIFDDINAS:
            return at.model_copy(update={"map_id": SURFACE})
        if at.map_id != WORLD:
            return at
        if (on_surface := surface_square(at)) is not None:
            return on_surface
        for map_id, piece in self._smallest_first:
            if piece.contains(at.x, at.y):
                return at.model_copy(update={"map_id": map_id})
        return at

    def drawn_beside(self, other: Coords, at: Coords) -> Coords | None:
        """Where ``other`` is on the very map that ``at`` is given on. None if it isn't there, or
        only seems to be within reach."""
        here, there = self.settle(at), self.settle(other)
        if here.map_id != there.map_id or _is_on_anachronia(here) != _is_on_anachronia(there):
            return None
        return Coords(
            x=there.x - here.x + at.x,
            y=there.y - here.y + at.y,
            plane=there.plane,
            map_id=at.map_id,
        )


def is_on_grid(x: float, y: float) -> bool:
    """Whether there can be such a square. Not a number and infinity aren't, either."""
    return _is_in(GRID, x, y)


def surface_square(at: Coords) -> Coords | None:
    """The same square on the surface map, if that shows it."""
    if at.map_id in {SURFACE, PRIFDDINAS}:
        return at.model_copy(update={"map_id": SURFACE})
    if at.map_id != WORLD:
        return None
    if _is_in(_MAINLAND, at.x, at.y):
        return at.model_copy(update={"map_id": SURFACE})
    if _is_in(_ANACHRONIA, at.x, at.y):
        east, north = _ANACHRONIA_MOVED
        return at.model_copy(update={"x": at.x + east, "y": at.y + north, "map_id": SURFACE})
    return None


def _is_on_anachronia(settled: Coords) -> bool:
    """Which nobody walks to, however near to Daemonheim the surface map has it."""
    if settled.map_id != SURFACE:
        return False
    east, north = _ANACHRONIA_MOVED
    return _is_in(_ANACHRONIA, settled.x - east, settled.y - north)


def _is_in(box: tuple[int, int, int, int], x: float, y: float) -> bool:
    west, south, east, north = box
    return west <= x < east and south <= y < north
