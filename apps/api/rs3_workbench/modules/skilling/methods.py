"""Training opportunities from the same places and access checks as item acquisition."""

import sqlite3
from collections import defaultdict
from collections.abc import Iterator

from pydantic import Field

from rs3_workbench.adapters.wiki_needs import PlaceRef
from rs3_workbench.adapters.wiki_pages import wiki_url
from rs3_workbench.clock import Clock
from rs3_workbench.core import requirements as req
from rs3_workbench.core.accounts import AccountContext
from rs3_workbench.core.acquisition import (
    Risk,
    fishing_level,
    is_wilderness,
    node_access,
    whereabouts,
)
from rs3_workbench.core.nearest import NearestTravel, RouteTravel, Whereabouts
from rs3_workbench.core.regions import Regions
from rs3_workbench.core.travel import TravelResolver
from rs3_workbench.core.view import View

MAX_METHODS = 30

# The drop table assigns Fishing levels even to clue scrolls and broken rods. Rarity
# isn't enough either (boots are uncommon). Keep raw catches and these named activities.
_SPECIAL_CATCHES = {
    "crystal fragment",
    "enriched fungal algae",
    "fresh monkfish (raw)",
    "frog spawn",
    "fungal algae",
    "fungal algae (croesus)",
    "large crystal urchin",
    "leaping salmon",
    "leaping sturgeon",
    "leaping trout",
    "magnetic minnow",
    "medium crystal urchin",
    "sea cucumber",
    "slimy eel",
    "sluglings",
    "small crystal urchin",
    "stone fish",
    "trout",
    "whitefish",
}

# A patch type can stand for a specific place, or a step in a quest.
_PATCH_REGIONS = {
    "crystal tree": "Prifddinas",
    "harmony pillar": "Prifddinas",
    "prifddinas": "Prifddinas",
    "harmony island": "Harmony Island",
    "menaphos": "Menaphos",
    "morytania": "Morytania",
}
_QUEST_SEEDS = {
    "kelda seed": "Forgettable Tale of a Drunken Dwarf",
    "blindweed seed": "Rum Deal",
    "hardy gout tubers": "My Arm's Big Adventure",
}


class TrainingPlace(View):
    location: str
    place_name: str


class TrainingMethod(View):
    level: int
    name: str
    detail: str
    location: str
    nearest_travel: RouteTravel | None = None
    risk: Risk = Field(default_factory=lambda: Risk(level="none_known"))
    wiki_url: str
    place_name: str | None = None
    other_places: list[TrainingPlace] = Field(default_factory=list)
    levels_away: int | None = None
    missing_requirements: list[str] = Field(default_factory=list)


class TrainingMethods(View):
    available_now: list[TrainingMethod] = Field(default_factory=list)
    upcoming_soon: list[TrainingMethod] = Field(default_factory=list)
    worth_unlocking: list[TrainingMethod] = Field(default_factory=list)


def _catches(conn: sqlite3.Connection) -> dict[str, set[tuple[int, str]]]:
    # Read each drop once, regardless of how many locations share the spot's page.
    catches = defaultdict(set)
    for row in conn.execute(
        "SELECT page_name AS source_page, item_name, drop_json FROM drops"
        " WHERE page_name IN (SELECT source_page FROM resource_nodes WHERE skill='Fishing')"
        " AND NOT coalesce(rare_drop_table, 0)"
    ):
        name = row["item_name"].casefold()
        if not name.startswith("raw ") and name not in _SPECIAL_CATCHES:
            continue
        if level := fishing_level(row):
            catches[row["source_page"]].add((level, row["item_name"]))
    return catches


def _risk(ctx: AccountContext, wild: bool) -> Risk:
    if wild:
        return Risk(
            level="dangerous", reasons=["In the Wilderness"], warn=ctx.policy.warn_dangerous
        )
    return Risk(level="none_known")


def _crop(row: sqlite3.Row, ctx: AccountContext, regions: Regions) -> TrainingMethod | None:
    patches = [patch.strip() for patch in (row["patch_type"] or "").split(",")]
    patches = [
        p
        for p in patches
        if not any(word in p.casefold() for word in ("dungeoneering", "daemonheim"))
    ]
    if not patches:
        return None
    # Patches are alternatives. Never recommend a Wilderness patch under a safe label.
    safe = [p for p in patches if not regions.is_wilderness(p)]
    choices = []
    for patch in safe or patches:
        region = next(
            (page for term, page in _PATCH_REGIONS.items() if term in patch.casefold()), patch
        )
        access = regions.access(ctx.account, region)
        choices.append(
            ([r.label for r in access.requirements if r.status != req.Status.MET], patch)
        )
    missing, patch = min(choices, key=lambda choice: len(choice[0]))
    if not ctx.account.is_members and "Members only" not in missing:
        missing.insert(0, "Members only")
    seed = row["seed_name"]
    if quest := _QUEST_SEEDS.get(seed.casefold()):
        if (progress := ctx.account.quest(quest)) and progress.status == "COMPLETED":
            return None  # A one-time step, not a repeatable crop.
        if not progress or progress.status != "STARTED":
            missing.append(f"During {quest}")
    if seed.casefold() == "white tree shoot":
        check = req.quest("Garden of Tranquillity", ctx.account, started_is_enough=True)
        if check.status != req.Status.MET:
            missing.append(check.label)
    detail = seed
    if row["yield_text"]:
        detail += f" · Yields {row['yield_text']} per harvest"
    return TrainingMethod(
        level=row["level"],
        name=row["crop_name"],
        detail=detail,
        location=patch,
        wiki_url=wiki_url(row["page_name"]),
        risk=_risk(ctx, not safe),
        missing_requirements=missing,
    )


def _candidates(
    conn: sqlite3.Connection, ctx: AccountContext, regions: Regions, skill: str, current: int | None
) -> Iterator[tuple[TrainingMethod, Whereabouts | None]]:
    if skill == "Farming":
        for row in conn.execute("SELECT * FROM farming_crops WHERE level IS NOT NULL ORDER BY id"):
            if (current is None or row["level"] <= current + 15) and (
                crop := _crop(row, ctx, regions)
            ):
                yield crop, None
        return

    catches = _catches(conn) if skill == "Fishing" else {}
    seen = set()
    for row in conn.execute("SELECT * FROM resource_nodes WHERE skill = ? ORDER BY id", (skill,)):
        page = row["source_page"]
        if skill == "Archaeology":
            # A hotspot has one row per material and artefact at the same site.
            key = (page, row["level"], row["location"], row["needs_json"], row["is_members_only"])
            if key in seen:
                continue
            seen.add(key)
        items = (
            [(row["level"], page if skill == "Archaeology" else row["item_name"])]
            if row["level"] is not None
            else catches.get(page, ())
        )
        nearby = [
            (level, name) for level, name in items if current is None or level <= current + 15
        ]
        if not nearby:
            continue
        place = PlaceRef(row["location"], row["location_page"], bool(row["is_inside"]))
        needs, notes = node_access(regions, row, place, ctx.account)
        missing = [r.label for r in needs if r.status != req.Status.MET]
        risk = _risk(ctx, is_wilderness(regions, place, row["league_region"]))
        where = whereabouts(row)
        for level, name in nearby:
            detail = " · ".join(filter(None, [page if page != name else "", row["notes"], *notes]))
            yield (
                TrainingMethod(
                    level=level,
                    name=name,
                    detail=detail,
                    location=place.text,
                    wiki_url=wiki_url(page),
                    place_name=place.page or place.text or None,
                    missing_requirements=missing,
                    risk=risk,
                ),
                where,
            )


def _group(rows: list[TrainingMethod], limit: int) -> list[TrainingMethod]:
    """Keep the best site for each method plus up to two interchangeable alternatives."""
    selected: dict[str, TrainingMethod] = {}
    for row in rows:
        key = row.name.casefold()
        if key not in selected:
            if len(selected) < limit:
                selected[key] = row
            continue
        first = selected[key]
        if (
            row.place_name
            and row.location != first.location
            and len(first.other_places) < 2
            and first.level == row.level
            and first.risk == row.risk
            and first.missing_requirements == row.missing_requirements
            and all(place.location != row.location for place in first.other_places)
        ):
            first.other_places.append(
                TrainingPlace(location=row.location, place_name=row.place_name)
            )
    return list(selected.values())


def methods(
    conn: sqlite3.Connection, ctx: AccountContext, skill: str, travel: TravelResolver, clock: Clock
) -> TrainingMethods:
    result = TrainingMethods()
    if skill not in {"Farming", "Fishing", "Mining", "Archaeology"}:
        return result
    current = ctx.account.skill_level(skill)
    regions = Regions(conn)
    destinations = {}
    for method, where in _candidates(conn, ctx, regions, skill, current):
        if current is not None:
            method.levels_away = max(method.level - current, 0)
        if current is None:
            result.upcoming_soon.append(method)
        elif method.missing_requirements and method.level <= current + 10:
            if method.level > current:
                method.missing_requirements.insert(0, f"{method.level} {skill}")
            result.worth_unlocking.append(method)
        elif method.level > current:
            result.upcoming_soon.append(method)
        else:
            result.available_now.append(method)
        if where:
            destinations[id(method)] = where
    result.available_now.sort(key=lambda m: (-m.level, m.risk.level == "dangerous", m.name))
    result.upcoming_soon.sort(
        key=lambda m: (m.level, len(m.missing_requirements), m.risk.level == "dangerous", m.name)
    )
    result.worth_unlocking.sort(
        key=lambda m: (len(m.missing_requirements), -m.level, m.risk.level == "dangerous", m.name)
    )
    result.available_now = _group(result.available_now, MAX_METHODS)
    result.upcoming_soon = _group(result.upcoming_soon, 8 if current is None else MAX_METHODS)
    result.worth_unlocking = _group(result.worth_unlocking, MAX_METHODS)
    if destinations:
        nearest = NearestTravel(conn, ctx.account, travel, regions, clock)
        cache: dict[Whereabouts, RouteTravel | None] = {}
        for method in [*result.available_now, *result.upcoming_soon, *result.worth_unlocking]:
            where = destinations[id(method)]
            if where not in cache:
                cache[where] = nearest.to(where)
            method.nearest_travel = cache[where]
    return result
