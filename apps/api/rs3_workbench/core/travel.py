"""Which teleports get this account near a place, and does it have them?"""

import math
from typing import Literal, NamedTuple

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
# And to have it for certain. Jagex tells nobody which lodestones are active, so most that nobody
# has confirmed are there all the same. This settles what is about as far, and no more than that.
_CONFIRMED_BONUS = 45
# What is locked is only worth pointing out if it saves this much of the way, and then only so
# many of them.
_CLOSER = 0.75
_MAX_LOCKED = 2
# With one that leads this close, those from beyond the region only make up the numbers.
_CLOSE_TILES = 200
_REGION_TILES = 300
_ENOUGH = 3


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


class TravelUnlock(BaseModel):
    """Something that only the player knows, and what it needs besides."""

    key: str
    label: str
    group: Literal["lodestone", "item"]
    # None as long as nobody has said.
    answer: bool | None
    # Whether this character can have it at all: "unknown" before its quests have been synced.
    reachable: Status
    requirements: list[Requirement]


class _Near(NamedTuple):
    """A teleport on the same map. Its option only has the distance in whole tiles."""

    tiles: float
    # The distance, less what else speaks for it. The lowest is the best.
    score: float
    option: TravelOption


class TravelResolver:
    def __init__(self, knowledge: Database, maps: GameMaps | None = None) -> None:
        self._db = knowledge
        self._maps = maps or GameMaps()
        self._held: list[Teleport] | None = None

    def preloaded(self) -> "TravelResolver":
        """The same, for asking about many places in a row: it reads the teleports only once."""
        copy = TravelResolver(self._db, self._maps)
        copy._held = self._teleports()
        return copy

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
        near: list[_Near] = []
        for teleport in self._teleports():
            landing = teleport.coords and self._maps.drawn_beside(teleport.coords, spot)
            if landing:
                option = _measured(_option(teleport, account, teleport.areas[0]), landing, spot)
                tiles = math.dist((landing.x, landing.y), (x, y))
                bonus = _FREE_BONUS if teleport.is_free else 0
                bonus += _CONFIRMED_BONUS if option.availability == "available" else 0
                near.append(_Near(tiles, tiles - bonus, option))
        measured = _nearest(near, limit)
        if self._maps.settle(spot).map_id == SURFACE and measured:
            return measured
        # Also those that were measured and passed over: being mentioned brings none of them back.
        known = {option.id for _, _, option in near}
        by_name = self.for_text(location_text, account, limit + len(known))
        mentioned = [option for option in by_name if option.id not in known]
        usable = [option for option in measured if option.availability != "locked"]
        # The nearest stay in their order, and go by the best that any of them can be had.
        at_best = min((_ORDER[option.availability] for option in usable), default=0)
        rank = {option.id: at_best for option in usable}
        # Python's sort keeps the order within each: first the measured, then the mentioned.
        return sorted(
            [*measured, *mentioned[: limit - len(measured)]],
            key=lambda option: rank.get(option.id, _ORDER[option.availability]),
        )

    def unlocks(self, account: Account) -> list[TravelUnlock]:
        """Everything about teleports that the player has to say, lodestones first."""
        found: dict[str, TravelUnlock] = {}
        for teleport in self._teleports():
            for requirement in teleport.unlock_requirements:
                if not (key := requirement.manual):
                    continue
                others = [
                    check
                    for check in _checks(teleport, account)
                    if check.kind != "manual" and check.status != Status.MET
                ]
                # A ring that leads to several places can be had for the one that needs the least.
                if key in found and len(found[key].requirements) <= len(others):
                    continue
                is_lodestone = teleport.kind == "lodestone"
                found[key] = TravelUnlock(
                    key=key,
                    label=teleport.name if is_lodestone else requirement.label or key,
                    group="lodestone" if is_lodestone else "item",
                    answer=account.unlocks.get(key),
                    reachable=req.worst(check.status for check in others),
                    requirements=others,
                )
        return sorted(found.values(), key=lambda unlock: unlock.group != "lodestone")

    def _teleports(self) -> list[Teleport]:
        if self._held is not None:
            return self._held
        with self._db.read() as conn:
            rows = conn.execute("SELECT payload_json FROM teleports ORDER BY sort_order")
            return [Teleport.model_validate_json(row["payload_json"]) for row in rows]


def _ranked(scored: list[tuple[float, TravelOption]], limit: int) -> list[TravelOption]:
    # Availability leads: a route you have beats a better one you'd need to unlock.
    scored.sort(key=lambda pair: (_ORDER[pair[1].availability], pair[0]))
    return [option for _, option in scored[:limit]]


def _nearest(near: list[_Near], limit: int) -> list[TravelOption]:
    """By how far they are, confirmed or not. Then the shortcuts that would be worth unlocking."""
    usable = [each for each in near if each.option.availability != "locked"]
    usable.sort(key=lambda each: each.score)
    closest = min((each.tiles for each in usable), default=math.inf)
    if closest < _CLOSE_TILES:
        distant = [each for each in usable if each.tiles > _REGION_TILES]
        padding = distant[: max(0, _ENOUGH - (len(usable) - len(distant)))]
        usable = [each for each in usable if each not in distant or each in padding]
    locked = [each for each in near if each.option.availability == "locked"]
    shortcuts = [each for each in locked if each.tiles < _CLOSER * closest]
    shortcuts.sort(key=lambda each: each.tiles)
    # However few are asked for, one of them can be used.
    shortcuts = shortcuts[: min(_MAX_LOCKED, limit - 1 if usable else limit)]
    return [each.option for each in [*usable[: limit - len(shortcuts)], *shortcuts]]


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
    checks = _checks(teleport, account)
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


def _checks(teleport: Teleport, account: Account) -> list[Requirement]:
    membership = req.membership(teleport.is_members, account)
    return [
        *([membership] if membership else []),
        *(_check(requirement, account) for requirement in teleport.unlock_requirements),
    ]


def _check(requirement: UnlockRequirement, account: Account) -> Requirement:
    if requirement.quest:
        return req.quest(requirement.quest, account)
    if requirement.quest_started:
        return req.quest(requirement.quest_started, account, started_is_enough=True)
    if requirement.skill:
        return req.skill(requirement.skill, requirement.level or 1, account)
    key = requirement.manual or ""
    return req.manual_unlock(key, requirement.label or key, account)
