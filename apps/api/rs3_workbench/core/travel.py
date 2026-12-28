"""Which teleports get this account near a place, and does it have them?"""

import math
from typing import Literal

from pydantic import BaseModel

from rs3_workbench.adapters.wiki_pages import wiki_url
from rs3_workbench.core import requirements as req
from rs3_workbench.core.accounts import Account
from rs3_workbench.core.maps import SURFACE, Coords, GameMaps
from rs3_workbench.core.requirements import Requirement, Status
from rs3_workbench.curated import Teleport, UnlockRequirement
from rs3_workbench.db.connection import Database
from rs3_workbench.db.knowledge import normalise_name

Availability = Literal["available", "unknown", "locked"]
Direction = Literal["here", "N", "NE", "E", "SE", "S", "SW", "W", "NW"]

_AVAILABILITY: dict[Status, Availability] = {
    Status.MET: "available",
    Status.UNKNOWN: "unknown",
    Status.UNMET: "locked",
}
_ORDER: dict[Availability, int] = {"available": 0, "unknown": 1, "locked": 2}

_COMPASS: tuple[Direction, ...] = ("E", "NE", "N", "NW", "W", "SW", "S", "SE")
# Near enough to see it from where one lands.
_HERE_TILES = 3
# Running covers two tiles in a game tick of 0.6 seconds.
_SECONDS_PER_TILE = 0.3
# What it is worth, in tiles, not to use up a charge or a rune.
_FREE_BONUS = 20
# What the player doesn't have for certain is only worth pointing out if it saves this much of the
# way, and then only so many of them.
_CLOSER = 0.65
_MAX_CLOSER = 2


class TravelOption(BaseModel):
    id: str
    name: str
    kind: str
    destination: str
    areas: list[str]
    tags: list[str]
    notes: str
    url: str
    availability: Availability
    requirements: list[Requirement]
    matched_on: str
    # Where it leads. From ``for_spot``, on the same map as the spot.
    coords: Coords | None = None
    # The rest is only known from ``for_spot``: how far it is from there, and which way.
    distance_tiles: int | None = None
    direction: Direction | None = None
    walk_seconds: int | None = None


class TravelResolver:
    def __init__(self, knowledge: Database, maps: GameMaps | None = None) -> None:
        self._db = knowledge
        self._maps = maps or GameMaps()

    def search(self, query: str, account: Account, limit: int = 12) -> list[TravelOption]:
        """Teleports whose area, alias, name or tag matches what was typed. If none does, those
        for the places it mentions: nothing goes to "Falador west mine", but plenty to Falador."""
        wanted = normalise_name(query)
        scored = []
        for teleport in self._teleports():
            if (hit := _match_query(teleport, wanted)) is not None:
                scored.append((hit[0], _option(teleport, account, hit[1])))
        return _ranked(scored, limit) or self.for_text(query, account, limit)

    def for_text(self, text: str, account: Account, limit: int = 6) -> list[TravelOption]:
        """Teleports for places *mentioned* in a sentence, such as a quest step."""
        haystack = f" {normalise_name(text)} "
        scored = []
        for teleport in self._teleports():
            mentioned = [
                (position, area)
                for position, area in enumerate(teleport.areas)
                if f" {normalise_name(area)} " in haystack
            ]
            if mentioned:
                # A longer place name is a more specific mention than "Falador".
                position, area = min(mentioned, key=lambda m: (-len(m[1]), m[0]))
                scored.append((position - len(area) / 100, _option(teleport, account, area)))
        return _ranked(scored, limit)

    def for_spot(
        self,
        account: Account,
        x: float,
        y: float,
        plane: int = 0,
        map_id: int = SURFACE,
        location_text: str = "",
        limit: int = 8,
    ) -> list[TravelOption]:
        """The teleports that lead nearest to a square, measured in a straight line.

        Underground, few or none lead to the same map. Then those for the places that
        ``location_text`` mentions are added, whose distance isn't known.
        """
        spot = Coords(x=x, y=y, plane=plane, map_id=map_id)
        near: list[tuple[float, TravelOption]] = []
        for teleport in self._teleports():
            landing = teleport.coords and self._maps.drawn_beside(teleport.coords, spot)
            if landing:
                option = _measured(_option(teleport, account, teleport.areas[0]), landing, spot)
                bonus = _FREE_BONUS if teleport.is_free else 0
                near.append((math.dist((landing.x, landing.y), (x, y)) - bonus, option))
        options = _nearest(near, limit)
        if self._maps.settle(spot).map_id == SURFACE and options:
            return options
        found = {option.id for option in options}
        options += [o for o in self.for_text(location_text, account, limit) if o.id not in found]
        # Python's sort keeps the order within each: first the measured, then the mentioned.
        return sorted(options, key=lambda option: _ORDER[option.availability])[:limit]

    def _teleports(self) -> list[Teleport]:
        with self._db.read() as conn:
            rows = conn.execute("SELECT payload_json FROM teleports ORDER BY sort_order")
            return [Teleport.model_validate_json(row["payload_json"]) for row in rows]


def _ranked(scored: list[tuple[float, TravelOption]], limit: int) -> list[TravelOption]:
    # Availability leads: a route you have beats a better one you'd need to unlock.
    scored.sort(key=lambda pair: (_ORDER[pair[1].availability], pair[0]))
    return [option for _, option in scored[:limit]]


def _nearest(near: list[tuple[float, TravelOption]], limit: int) -> list[TravelOption]:
    """As ``_ranked``, but what would save much of the way is in it even if it isn't at hand."""
    ranked = _ranked(near, len(near))
    if not ranked:
        return []
    best = ranked[0]
    enough = _CLOSER * (best.distance_tiles or 0)
    closer = [
        option
        for _, option in sorted(near, key=lambda pair: pair[0])
        if option.availability != best.availability and (option.distance_tiles or 0) < enough
    ][:_MAX_CLOSER]
    wanted = {option.id for option in closer}
    others = [option.id for option in ranked if option.id not in wanted]
    wanted.update(others[: max(0, limit - len(wanted))])
    return [option for option in ranked if option.id in wanted][:limit]


def _measured(option: TravelOption, landing: Coords, spot: Coords) -> TravelOption:
    east, north = spot.x - landing.x, spot.y - landing.y
    distance = math.hypot(east, north)
    eighth = round(math.atan2(north, east) / (math.pi / 4)) % 8
    return option.model_copy(
        update={
            "coords": landing,
            "distance_tiles": round(distance),
            "direction": "here" if distance <= _HERE_TILES else _COMPASS[eighth],
            "walk_seconds": round(distance * _SECONDS_PER_TILE),
        }
    )


def _match_query(teleport: Teleport, wanted: str) -> tuple[float, str] | None:
    if not wanted:
        return None
    for position, area in enumerate(teleport.areas):
        if normalise_name(area) == wanted:
            return position, area
    candidates = [
        (10, teleport.aliases),
        (20, teleport.areas),
        (30, [teleport.name, teleport.destination]),
        (40, teleport.tags),
    ]
    for score, texts in candidates:
        for text in texts:
            if f" {wanted}" in f" {normalise_name(text)}":
                return score, text
    return None


def _option(teleport: Teleport, account: Account, matched_on: str) -> TravelOption:
    membership = req.membership(teleport.is_members, account)
    checks = [
        *([membership] if membership else []),
        *(_check(requirement, account) for requirement in teleport.unlock_requirements),
    ]
    return TravelOption(
        **teleport.model_dump(
            include={"id", "name", "kind", "destination", "areas", "tags", "notes"}
        ),
        url=wiki_url(teleport.page),
        availability=_AVAILABILITY[req.worst(check.status for check in checks)],
        requirements=checks,
        matched_on=matched_on,
        coords=teleport.coords,
    )


def _check(requirement: UnlockRequirement, account: Account) -> Requirement:
    if requirement.quest:
        return req.quest(requirement.quest, account)
    if requirement.quest_started:
        return req.quest(requirement.quest_started, account, started_is_enough=True)
    if requirement.skill:
        return req.skill(requirement.skill, requirement.level or 1, account)
    key = requirement.manual or ""
    return req.manual_unlock(key, requirement.label or key, account)
