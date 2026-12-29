"""Catalogues that take more than copying a bucket.

Six of them: what lies on the ground, what grows from which seed, shops, places and what they are
in, where to mine, fish and excavate, and what quests give. Each is small, and always read as a
whole. That is a handful of requests, fewer than asking what became of every page that changed.

What is read replaces all that there was. So an answer that can't be the whole of it, as it is
empty, broken, or without a kind of row that there always is, is an error and never a catalogue.
"""

import json
import math
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import Any

from rs3_workbench.adapters import wikitext
from rs3_workbench.adapters.wiki_bucket import BucketClient, Row
from rs3_workbench.adapters.wiki_html import clip
from rs3_workbench.adapters.wiki_needs import parse_needs, parse_place
from rs3_workbench.adapters.wiki_pages import MAX_TITLES_PER_REQUEST, PageSource, WikiPages
from rs3_workbench.core.maps import MAX_MAP_ID, SURFACE, is_on_grid
from rs3_workbench.core.requirements import Need
from rs3_workbench.core.skills import canonical_skill
from rs3_workbench.db.knowledge import normalise_name, quest_key
from rs3_workbench.errors import UpstreamError

# Table -> its rows.
Tables = dict[str, list[Row]]
Sources = dict[str, list[Row]]

SPAWN_TEMPLATE = "ItemSpawnLine"
ANY_SKILL = "Any"
COMBAT = "Combat"

_MAX_NOTE_CHARS = 240
# Of a reward. What a lamp can't be used on comes last, and must not be cut off.
_MAX_REWARD_CHARS = 1000
# Any larger number is a mistake, and too large a one doesn't fit in the database.
_MAX_INT = 2**31
_COORDS = re.compile(
    r"^\s*(?:x\s*[:=]\s*)?(-?\d+(?:\.\d+)?)\s*,\s*(?:y\s*[:=]\s*)?(\d+(?:\.\d+)?)\s*$"
)
# Up to the end of both fields, or "y:1e400" would be 1.
_PIN = re.compile(r"(?:^|[,\s])x:(-?\d+(?:\.\d+)?),y:(\d+(?:\.\d+)?)(?=[,\s]|$)")
_NOTHING = frozenset({"", "none", "n/a", "no", "nothing", "unknown"})
_REMOVED = re.compile(r"^\s*\|\s*removal\s*=\s*\S", re.MULTILINE)
_NOT_OBTAINABLE = re.compile(r"\bun(?:obtainable|available)\b|\bhistorical\b", re.IGNORECASE)


@dataclass(frozen=True)
class Catalogue:
    name: str
    # The first is what counts as its rows.
    tables: tuple[str, ...]
    buckets: tuple[str, ...] = ()
    read: Callable[[Sources], Tables] | None = None
    # Columns of the first table that at least one row always has.
    filled: tuple[str, ...] = ()
    # And the skills that it always has rows for.
    skills: tuple[str, ...] = ()


class CatalogueClient:
    def __init__(self, buckets: BucketClient, pages: WikiPages) -> None:
        self._buckets = buckets
        self._pages = pages

    async def fetch(self, name: str) -> Tables:
        """The whole catalogue. Raises rather than returning a part of it."""
        catalogue = CATALOGUES[name]
        if catalogue.read is None:
            return await self._fetch_spawns(await self._titles_with_spawns())
        sources = {}
        for bucket in catalogue.buckets:
            sources[bucket] = await self._buckets.fetch_all(bucket)
            if not sources[bucket]:
                raise UpstreamError(f"The wiki's '{bucket}' came back empty")
        return _complete(catalogue, catalogue.read(sources))

    async def fetch_after(self, name: str, changed: set[str], held: set[str]) -> Tables | None:
        """The same, or None if none of the ``changed`` pages can have made a difference to it.

        ``held`` are the pages that it was read from. For what comes from a bucket it is no
        cheaper to find out than to read all of it.
        """
        if CATALOGUES[name].read:
            return await self.fetch(name)
        titles = await self._titles_with_spawns()
        if changed.isdisjoint(held.union(titles)):
            return None
        return await self._fetch_spawns(titles)

    async def _titles_with_spawns(self) -> list[str]:
        titles = await self._pages.fetch_titles_using(SPAWN_TEMPLATE)
        if not titles:
            raise UpstreamError("The wiki's list of pages with item spawns came back empty")
        return titles

    async def _fetch_spawns(self, titles: list[str]) -> Tables:
        sources = await self._pages.fetch_sources(titles, batch=MAX_TITLES_PER_REQUEST)
        rows = [row for page in filter(None, sources.values()) for row in parse_spawns(page)]
        return _complete(CATALOGUES["item_spawns"], {"item_spawns": rows})


def _complete(catalogue: Catalogue, tables: Tables) -> Tables:
    """The same. Raises if something is missing that the wiki is sure to have."""
    rows = tables[catalogue.tables[0]]
    lacking = [table for table in catalogue.tables if not tables[table]]
    lacking += [column for column in catalogue.filled if all(row[column] is None for row in rows)]
    lacking += [skill for skill in catalogue.skills if all(row["skill"] != skill for row in rows)]
    if lacking:
        raise UpstreamError(
            f"The wiki's data for '{catalogue.name}' is incomplete: no {', '.join(lacking)} in it"
        )
    return tables


# ------------------------------------------------------------------------------ spawns


def parse_spawns(page: PageSource) -> list[Row]:
    """What the page says lies around. Nothing, if it was taken out of the game."""
    text = wikitext.strip_comments(page.text)
    if _REMOVED.search(text) and "{{infobox" in text.casefold():
        return []
    rows = []
    for template in _templates(text, SPAWN_TEMPLATE.casefold()):
        named = template.named
        requirements = named.get("requirements", "")
        needs = _parse_needs(requirements)
        told = named.get("text", "")
        place = parse_place(named.get("location") or named.get("loc"))
        if not place.text or _NOT_OBTAINABLE.search(f"{requirements} {place.text}"):
            continue
        spots = [
            spot
            for position in template.positional
            if (match := _COORDS.match(position)) and (spot := _square(match))
        ]
        name = wikitext.plain_text(named.get("name", "")) or page.title
        note = clip(wikitext.plain_text(told), _MAX_NOTE_CHARS) or None
        rows.append(
            {
                "page_name": page.title,
                "item_name": name,
                "item_key": normalise_name(name),
                "location": place.text,
                "location_page": place.page,
                "is_inside": int(place.is_inside),
                "league_region": _region(named.get("leagueregion")),
                "is_members_only": _yes_no(named.get("members") or named.get("mem")),
                "requirements": _said(needs),
                "needs_json": _needs(needs),
                "map_id": _map_id(named.get("mapid")),
                "plane": _plane(named.get("plane")),
                "x": spots[0][0] if spots else None,
                "y": spots[0][1] if spots else None,
                "spawn_count": max(1, len(spots)),
                "coords_json": json.dumps(spots, separators=(",", ":")),
                "note": note,
            }
        )
    return rows


def _templates(text: str, key: str) -> Iterator[wikitext.Template]:
    """However deep they are in others: some spawns are in tabs, or in a table's cells."""
    for start, end, template in wikitext.iter_templates(text):
        if template.key.replace(" ", "") == key:
            yield template
        else:
            yield from _templates(text[start + 2 : end - 2], key)


# ------------------------------------------------------------------------------ buckets


def _farming_crops(sources: Sources) -> Tables:
    rows = []
    for row in sources["infobox_seed"]:
        seed = _text(row.get("seed")) or row["page_name"]
        patches = [_unbracketed(patch) for patch in _texts(row.get("patch"))]
        yields = _text(row.get("yield_per_harvest"))
        for crop in _json_list(row, "crop_json"):
            name = _text(crop.get("name"))
            # What only gives experience isn't a crop, and berries list the seed they grow from.
            if name.casefold() in _NOTHING or crop.get("skill") or _is_same(name, seed):
                continue
            rows.append(
                {
                    "page_name": row["page_name"],
                    "crop_name": name,
                    "crop_key": normalise_name(name),
                    "seed_name": seed,
                    "seed_key": normalise_name(seed),
                    "level": _int(row.get("level")),
                    "patch_type": ", ".join(patches) or None,
                    # The wiki's "-1" is for one that varies.
                    "yield_text": None if yields in ("", "-1") else yields,
                }
            )
    return {"farming_crops": _distinct(rows)}


def _shops(sources: Sources) -> Tables:
    rows = []
    for row in sources["infobox_shop"]:
        place = parse_place(row.get("location"))
        name = _text(_json_object(row, "json").get("name")) or row["page_name"]
        rows.append(
            {
                "page_name": row["page_name"],
                "shop_name": name,
                # Shop lines go by the page.
                "shop_key": normalise_name(row["page_name"]),
                "location_text": place.text,
                "location_page": place.page,
                "is_inside": int(place.is_inside),
                "owner": _text(row.get("owner")) or None,
                "is_members_only": _members(row),
                "league_region": _region(row.get("league_region")),
            }
        )
    return {"shops": _distinct(rows)}


def _locations(sources: Sources) -> Tables:
    rows = []
    for row in sources["infobox_location"]:
        parent = parse_place(row.get("location"))
        teleports = _text(re.sub(r"^\*+\s*", "; ", row.get("teleport") or "", flags=re.MULTILINE))
        teleports = teleports.strip("; ").replace(" ;", ";")
        rows.append(
            {
                "page_name": row["page_name"],
                "location_name": row["page_name"],
                "location_key": normalise_name(row["page_name"]),
                "parent_location": parent.text,
                "parent_page": parent.page,
                "is_inside": int(parent.is_inside),
                "league_region": _region(row.get("league_region")),
                "teleports_text": None if teleports.casefold() in _NOTHING else teleports,
                "is_members_only": _members(row),
            }
        )
    return {"locations": _distinct(rows)}


def _resource_nodes(sources: Sources) -> Tables:
    """Rocks, fishing spots and hotspots, each once for every place that it is in."""
    rows = [*_mines(sources), *_fishing_spots(sources), *_hotspots(sources)]
    return {"resource_nodes": _distinct(rows)}


def _mines(sources: Sources) -> Iterator[Row]:
    ores: dict[str, dict[str, int | None]] = {}
    for row in sources["infobox_ore"]:
        found = ores.setdefault(row["page_name"], {})
        # Some bucket fields arrive as a list even for a single value. Do not
        # guess how multiple different levels map to multiple ores.
        value = row.get("level")
        level = _int(value[0] if isinstance(value, list) and len(value) == 1 else value)
        for ore in _texts(row.get("ore")):
            if ore.casefold() in _NOTHING:
                continue
            held = found.get(ore, level)  # a gem rock has one for each of its kinds
            found[ore] = level if held is None or level is None else min(held, level)
    known = _MineSites(sources["resource_locations"])
    for row in sources["infobox_mine_location"]:
        site = _text(row.get("site"))
        if not site:
            continue
        league_region, needs = known.about(site)
        pins = _json_object(row, "map_args")
        place = parse_place(row["site"])
        count = _int(row.get("instances"))
        name, _, part = site.partition("#")
        for ore, level in ores.get(row["page_name"], {}).items():
            yield _node(
                source_page=row["page_name"],
                item_name=ore,
                skill="Mining",
                level=level,
                location=f"{name} ({part})" if part else name,
                location_page=wikitext.page_title(name) if place.page else None,
                is_inside=1,
                league_region=league_region,
                needs=needs,
                pins=pins,
                notes=f"{count} {'rock' if count == 1 else 'rocks'}" if count else None,
            )


class _MineSites:
    """What the wiki says of each place with rocks, in rows of their own.

    These name a place with or without the section of its page: "Dondakan's mine#During quest".
    One place can have several rows, for parts of it or for before and after a quest. Unless its
    name says which of them is meant, it takes all that any of them asks for: better to doubt
    whether somebody can get there than to say that they can.
    """

    def __init__(self, rows: list[Row]) -> None:
        self._by_name: defaultdict[str, list[Row]] = defaultdict(list)
        for row in rows:
            for name in {_site_key(row.get("location")), _site_key(row["page_name"])}:
                self._by_name[name].append(row)
                if (whole := _site_key(name.partition("#")[0])) != name:
                    self._by_name[whole].append(row)
        self._by_name.pop("", None)

    def about(self, site: str) -> tuple[str | None, list[Need]]:
        """The region it is in, and what it takes to get there."""
        whole = _site_key(site.partition("#")[0])
        names = (_site_key(site), whole, whole.removesuffix(" mine"))
        rows = next((self._by_name[name] for name in names if name in self._by_name), [])
        # "X mine (some quest)" is a page of its own, though its place is given as "X mine".
        rows = [row for row in rows if _site_key(row["page_name"]) == names[0]] or rows
        regions = [region for row in rows if (region := _region(row.get("league_region")))]
        region = next((r for r in regions if r.casefold() == "wilderness"), None)
        needs = [need for row in rows for need in _parse_needs(row.get("requirements"))]
        return region or next(iter(regions), None), _taken_together(needs)


def _site_key(name: Any) -> str:
    page, _, part = _text(name).partition("#")
    return "#".join(filter(None, (normalise_name(page), normalise_name(part))))


def _taken_together(needs: list[Need]) -> list[Need]:
    """Each quest and skill once. Where one part takes a finished quest and another only some of
    it, being on that quest may do. That is what "partial" stands for."""
    found: dict[tuple[str, str], Need] = {}
    for need in needs:
        key = (need.kind, normalise_name(need.name))
        held = found.get(key)
        if held and need.kind == "quest" and held.stage != need.stage:
            need = need.model_copy(update={"stage": "partial"})
        elif held:
            need = max(held, need, key=lambda each: each.level)
        found[key] = need
    return list(found.values())


def _fishing_spots(sources: Sources) -> Iterator[Row]:
    for row in sources["fishingspotlocline"]:
        about = _json_object(row, "json")
        place = parse_place(about.get("loc") or row.get("location"))
        if not place.text:
            continue
        yield _node(
            source_page=row["page_name"],
            item_name=row["page_name"],
            skill="Fishing",
            level=None,
            location=place.text,
            location_page=place.page,
            is_inside=int(place.is_inside),
            league_region=_region(about.get("leagueRegion")),
            is_members_only=_yes_no(about.get("mem")),
            needs=_parse_needs(about.get("requirements")),
            pins=about,
            notes=_text(about.get("shortname")) or None,
        )


def _hotspots(sources: Sources) -> Iterator[Row]:
    for row in sources["infobox_excavation_hotspot"]:
        sites = _texts(row.get("dig_site")) or [""]
        for item in [*_texts(row.get("materials")), *_texts(row.get("artefacts"))]:
            if item.casefold() in _NOTHING:
                continue
            for site in sites:
                yield _node(
                    source_page=row["page_name"],
                    item_name=item,
                    skill="Archaeology",
                    level=_int(row.get("level")),
                    location=site,
                    location_page=site or None,
                    is_inside=int(bool(site)),
                )


def _node(
    *,
    needs: Iterable[Need] = (),
    pins: dict[str, Any] | None = None,
    league_region: str | None = None,
    is_members_only: int | None = None,
    notes: str | None = None,
    **row: Any,
) -> Row:
    x, y = _first_pin(pins or {})
    return {
        **row,
        "item_key": normalise_name(row["item_name"]),
        "league_region": league_region,
        "is_members_only": is_members_only,
        "requirements": _said(needs),
        "needs_json": _needs(needs),
        "map_id": _map_id((pins or {}).get("mapID")),
        "plane": _plane((pins or {}).get("plane")),
        "x": x,
        "y": y,
        "notes": notes,
    }


def _first_pin(pins: dict[str, Any]) -> tuple[float | None, float | None]:
    """The first of the numbered ones: "4460, 3395", or "objectid:113203,x:1177,y:4188"."""
    for key in sorted((key for key in pins if key.isdigit()), key=int):
        value = str(pins[key])
        match = _PIN.search(value.replace(" ", "")) or _COORDS.match(value)
        if match and (spot := _square(match)):
            return spot[0], spot[1]
    return None, None


# ------------------------------------------------------------------------------ quest rewards

_XP_SPAN = re.compile(r'<span class="xpreward"([^>]*)>')
_ATTRIBUTE = re.compile(r'data-(\w+)="([^"]*)"')
_XP_LISTED = re.compile(r"^(.+?):\s*([\d,.]+)")
_XP_WORDS = re.compile(r"\b(\d[\d,]*(?:\.\d+)?)\s+(?:bonus\s+)?(?:experience|xp)\b", re.IGNORECASE)
# Without a marked-up amount, this is what tells a free choice of skill.
_FREE_CHOICE = re.compile(
    r"\b(?:any|a|one)\s+(?:non-combat\s+|combat\s+)?skills?\b|\bskills?\s+of\s+(?:your|their)\b"
    r"|\bchosen skills?\b|\bof (?:your|their|the player's) choice\b",
    re.IGNORECASE,
)


def _quest_rewards(sources: Sources) -> Tables:
    quests, amounts = [], []
    for row in sources["quest_rewards"]:
        page = row["page_name"]
        about = {"page_name": page, "quest_key": quest_key(page), "quest_name": page}
        source = row.get("rewards") or ""
        lines = [line for line in source.split("\n") if line.strip()]
        found = [reward for line in lines for reward in _rewards_in(line)]
        marked = {reward["skill"] for reward in found}
        for listed in _texts(row.get("rewards_skill_xp")):
            # Another way of saying what the lines do, and all there is if they say it in words.
            match = _XP_LISTED.match(listed)
            skill = match and _reward_skill(match[1])
            if match and skill and skill not in marked and (xp := _amount(match[2])):
                found.append({"skill": skill, "xp": xp, "is_lamp": 0, "notes": None})
        summary = "\n".join(filter(None, (_reward_line(line) for line in lines)))
        points = _int(row.get("quest_points"))
        quests.append({**about, "quest_points": points, "summary": clip(summary, 4000)})
        amounts += [{**about, **reward} for reward in found]
    return {"quest_rewards": _distinct(quests), "quest_xp_rewards": amounts}


def _rewards_in(line: str) -> list[Row]:
    text = _reward_line(line)
    is_lamp = int(re.search(r"\blamps?\b", text, re.IGNORECASE) is not None)
    best: dict[str, float] = {}
    is_bonus = False
    for span in _XP_SPAN.finditer(line):
        about = dict(_ATTRIBUTE.findall(span[1]))
        skill, xp = _reward_skill(about.get("skill", "")), _amount(about.get("xp", ""))
        is_bonus = is_bonus or about.get("bonus") == "true"
        if skill and xp:
            # "450,000 experience (3 lamps of 150,000)" is one reward, told twice.
            best[skill] = max(xp, best.get(skill, 0))
    if not best and _FREE_CHOICE.search(text) and (told := _XP_WORDS.findall(text)):
        is_combat = re.search(r"\bcombat (?:skills?|xp lamp)\b", text, re.IGNORECASE)
        skill = COMBAT if is_combat else ANY_SKILL
        if xp := max(filter(None, map(_amount, told)), default=None):
            best[skill] = xp
    note = clip(text, _MAX_REWARD_CHARS)
    if is_bonus and "bonus" not in note.casefold():
        note = f"Bonus experience. {note}"
    return [
        {"skill": skill, "xp": xp, "is_lamp": is_lamp, "notes": note} for skill, xp in best.items()
    ]


_SKILL_ICON = re.compile(r"\[\[File:[^\]|]*(?:\|[^\]|]*)*?\|link=([^\]|]+)[^\]]*\]\]")


def _reward_line(line: str) -> str:
    """As the wiki shows it, where some skills are only there as their icon."""

    def name(icon: re.Match[str]) -> str:
        return canonical_skill(icon[1]) or ("combat" if icon[1] == "combat level" else "")

    text = wikitext.plain_text(_SKILL_ICON.sub(name, line).replace("&nbsp;", " ")).lstrip("*#: ")
    text = re.sub(r"\b(\w+) \1\b", r"\1", text)
    return "" if text.startswith("{|") else text


def _reward_skill(name: str) -> str | None:
    if skill := canonical_skill(name):
        return skill
    match name.strip().casefold():
        case "combat":
            return COMBAT
        case "skill" | "any":
            return ANY_SKILL
        case _:
            return None


def _amount(text: str) -> float | None:
    try:
        amount = float(text.replace(",", "").rstrip("."))
    except ValueError:
        return None
    return amount if math.isfinite(amount) and amount < _MAX_INT else None


# ------------------------------------------------------------------------------ helpers


def _text(value: Any) -> str:
    text = wikitext.plain_text(value) if isinstance(value, str) else ""
    return "" if text.casefold() == "n/a" else text


def _texts(value: Any) -> list[str]:
    """The API gives a list, or the only one there is by itself."""
    values = value if isinstance(value, list) else [value]
    return list(dict.fromkeys(filter(None, map(_text, values))))


def _unbracketed(patch: str) -> str:
    """The page "Blindweed patch (patch)" is about a blindweed patch."""
    return re.sub(r"\s*\((?:patch|farming)\)$", "", patch, flags=re.IGNORECASE)


def _parse_needs(requirements: Any) -> list[Need]:
    return parse_needs(requirements if isinstance(requirements, str) else "")


def _said(needs: Iterable[Need]) -> str | None:
    return " · ".join(need.text for need in needs) or None


def _needs(needs: Iterable[Need]) -> str:
    return json.dumps([need.model_dump(exclude_defaults=True) for need in needs])


def _region(value: Any) -> str | None:
    text = _text(value)
    return None if text.casefold() in _NOTHING else text


def _members(row: Row) -> int | None:
    """Asked for as version 2 it is a boolean. Elsewhere "" may mean either, but the infobox
    says so in words."""
    told = row.get("is_members_only")
    if isinstance(told, bool):
        return int(told)
    listed = _yes_no(_json_object(row, "json").get("members"))
    return listed if listed is not None else _yes_no(told)


def _yes_no(value: Any) -> int | None:
    match value.strip().casefold() if isinstance(value, str) else value:
        case "yes" | "true" | True:
            return 1
        case "no" | "false" | False:
            return 0
        case _:
            return None


def _map_id(value: Any) -> int:
    """The surface unless it says otherwise. "-1" is all maps at once, seen from the surface."""
    number = _int(value)
    return number if number is not None and 0 <= number <= MAX_MAP_ID else SURFACE


def _plane(value: Any) -> int:
    number = _int(value)
    return number if number in (1, 2, 3) else 0


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(str(value).replace(",", "").strip())
    except ValueError:
        return None
    return number if abs(number) < _MAX_INT else None


def _square(pin: re.Match[str]) -> list[float] | None:
    """None for a slip of the pen. The place is still known by its name then."""
    x, y = float(pin[1]), float(pin[2])
    if not is_on_grid(x, y):
        return None
    return [int(value) if value.is_integer() else value for value in (x, y)]


def _json(row: Row, column: str, kind: type) -> Any:
    """None if the row has nothing there. Anything but what it should be is no answer at all."""
    if (text := row.get(column)) is None:
        return None
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        value = None
    if not isinstance(value, kind):
        raise UpstreamError(f"The wiki's data about '{row['page_name']}' has a broken '{column}'")
    return value


def _json_object(row: Row, column: str) -> dict[str, Any]:
    return _json(row, column, dict) or {}


def _json_list(row: Row, column: str) -> list[dict[str, Any]]:
    return [entry for entry in _json(row, column, list) or [] if isinstance(entry, dict)]


def _is_same(one: str, other: str) -> bool:
    return normalise_name(one) == normalise_name(other)


def _distinct(rows: Iterable[Row]) -> list[Row]:
    return list({json.dumps(row, sort_keys=True): row for row in rows}.values())


CATALOGUES: dict[str, Catalogue] = {
    catalogue.name: catalogue
    for catalogue in (
        Catalogue("item_spawns", ("item_spawns",)),
        Catalogue("farming_crops", ("farming_crops",), ("infobox_seed",), _farming_crops),
        Catalogue("shops", ("shops",), ("infobox_shop",), _shops, filled=("location_page",)),
        Catalogue(
            "locations",
            ("locations",),
            ("infobox_location",),
            _locations,
            filled=("parent_page", "league_region"),
        ),
        Catalogue(
            "resource_nodes",
            ("resource_nodes",),
            (
                "resource_locations",
                "infobox_mine_location",
                "fishingspotlocline",
                "infobox_ore",
                "infobox_excavation_hotspot",
            ),
            _resource_nodes,
            filled=("x", "league_region", "requirements"),
            skills=("Mining", "Fishing", "Archaeology"),
        ),
        Catalogue(
            "quest_rewards",
            ("quest_rewards", "quest_xp_rewards"),
            ("quest_rewards",),
            _quest_rewards,
        ),
    )
}
