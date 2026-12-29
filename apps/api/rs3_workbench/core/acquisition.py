"""How can *this* account get an item?

Two passes over a tree of items and routes:

1. **Expand** breadth-first from the requested item, so that when the node budget runs out it
   is the deepest detail that goes missing, never a whole alternative at the top.
2. **Evaluate** bottom-up. A route's own requirements and the best route for each ingredient
   decide its eligibility, at every depth. Only then are routes ranked.

Variants are different items. A recipe for a 3-dose potion is no source of the 4-dose one,
except through an explicit ``DoseConversion`` that counts doses.

Routes that are merely unproven (``unknown``) stay in the ranking; routes known to be
impossible are listed separately with the reasons.
"""

import json
import math
import re
import sqlite3
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, NamedTuple

from pydantic import BaseModel, Field

from rs3_workbench.adapters.wiki_bucket import chunked
from rs3_workbench.adapters.wiki_needs import PlaceRef, parse_place
from rs3_workbench.adapters.wiki_pages import wiki_url
from rs3_workbench.clock import Clock, utcnow
from rs3_workbench.core import requirements as req
from rs3_workbench.core.accounts import Account, AccountContext
from rs3_workbench.core.maps import Coords
from rs3_workbench.core.nearest import NearestTravel, RouteTravel, Whereabouts
from rs3_workbench.core.policy import AccountPolicy, GePolicy
from rs3_workbench.core.prices import ItemPrice, lookup_price
from rs3_workbench.core.regions import Access, Regions
from rs3_workbench.core.requirements import Need, Requirement, Status
from rs3_workbench.core.skills import canonical_skill
from rs3_workbench.core.travel import TravelResolver
from rs3_workbench.core.view import View
from rs3_workbench.db.connection import Database
from rs3_workbench.db.knowledge import get_state, normalise_name

Method = Literal["ge", "spawn", "shop", "craft", "gather", "disassembly", "drop"]
RiskLevel = Literal["none_known", "elevated", "unknown", "dangerous"]
# What has to be done for what the wiki calls a drop: fight, use a skill, or open something.
DropKind = Literal["combat", "gathering", "loot"]
NodeState = Literal["resolved", "no_known_source", "cycle", "budget_exhausted"]

DEFAULT_MAX_NODES = 120
MAX_ROUTES_ROOT = 12
MAX_ROUTES_NESTED = 4
MAX_DISASSEMBLY_SOURCES = 6
# Of one kind, for the requested item: spawns that differ in nothing but where they are, and
# those that need an unlock first. These are kept apart, or a long list would push them out.
MAX_SPAWNS = 5
MAX_LOCKED = 6
# How many places a route lists, the handiest first.
MAX_LOCATIONS = 6
IN_THE_WILDERNESS = " in the Wilderness"
DANGEROUS_COMBAT_LEVEL = 90
# In one query. SQLite's own limit is 32,766.
MAX_SQL_NAMES = 5000
# As the wiki's drop tables call them. Any others have nothing to do with a fight.
COMBAT_DROPS = frozenset({"combat", "slayer"})
GATHERING_SKILLS = frozenset(
    {"Mining", "Woodcutting", "Fishing", "Hunter", "Farming", "Archaeology", "Divination"}
)
# The other kinds that mean no fight. The first five aren't skills: "sof" and "th" are for what was
# Squeal of Fortune and Treasure Hunter. Those that this leaves out, such as "magic", could be one.
LOOT_DROPS = frozenset({"reward", "search", "sof", "store", "th"}) | {
    *("agility", "construction", "cooking", "crafting", "firemaking", "fletching", "herblore"),
    *("invention", "prayer", "runecrafting", "smithing", "summoning", "thieving"),
}
INVENTION_PREREQUISITES = (("Crafting", 80), ("Divination", 80), ("Smithing", 80))

_RISK_ORDER: dict[RiskLevel, int] = {
    "none_known": 0,
    "elevated": 1,
    "unknown": 2,
    "dangerous": 3,
}
_IRONMAN_ORDER: dict[Method, int] = {
    "spawn": 0,
    "shop": 1,
    "ge": 1,
    "gather": 2,
    "craft": 2,
    "disassembly": 3,
    "drop": 4,
}
_MAIN_ORDER: dict[Method, int] = {
    "ge": 0,
    "spawn": 1,
    "shop": 2,
    "gather": 3,
    "craft": 3,
    "disassembly": 4,
    "drop": 5,
}


class Risk(View):
    level: RiskLevel
    reasons: list[str] = Field(default_factory=list)
    # Set for hardcore accounts whenever safety is not established, "unknown" included.
    warn: bool = False


class Evidence(BaseModel):
    source: str
    page: str
    url: str


class TeammateCapability(BaseModel):
    """A group member who could do this. Says nothing about whether they will."""

    account_id: str
    rsn: str
    status: Status
    summary: str
    action: Literal["make", "grow", "gather"] = "make"


class DropChance(BaseModel):
    """Per-kill odds as the wiki states them. Deliberately not turned into a kill count."""

    rarity: str
    quantity: str
    from_rare_drop_table: bool = False


class DoseConversion(BaseModel):
    """Decanting: the same number of doses, in flasks of another size."""

    from_item: str
    from_doses: int
    to_doses: int
    # How many of ``from_item`` the request takes, rounded up. None when there is no quantity.
    from_quantity: int | None

    @classmethod
    def plan(
        cls, from_item: str, from_doses: int, to_doses: int, quantity: int | None
    ) -> "DoseConversion":
        needed = None if quantity is None else math.ceil(quantity * to_doses / from_doses)
        return cls(
            from_item=from_item, from_doses=from_doses, to_doses=to_doses, from_quantity=needed
        )

    @property
    def ratio(self) -> str:
        shared = math.gcd(self.from_doses, self.to_doses)
        taken, given = self.to_doses // shared, self.from_doses // shared
        return f"{taken} × ({self.from_doses}) decant into {given} × ({self.to_doses})"


class Route(View):
    method: Method
    title: str
    status: Status
    requirements: list[Requirement] = Field(default_factory=list)
    blocked_by: list[str] = Field(default_factory=list)
    # Consumed. Quantities cover the whole request, rounded up to whole batches.
    inputs: list["ItemNode"] = Field(default_factory=list)
    # Reused, so never multiplied by the number of batches.
    tools: list[str] = Field(default_factory=list)
    facility: str | None = None
    # Where to gather it or pick it up, the handiest places first.
    locations: list[str] = Field(default_factory=list)
    # Of a spawn: how many of them lie there at a time.
    spawn_count: int | None = None
    # And where on the map: the first of them, or None if the wiki doesn't say.
    coords: Coords | None = None
    # The best way to the first of those places. Only for what was asked for, not its ingredients.
    nearest_travel: RouteTravel | None = None
    # What the recipe makes. When that isn't the item itself, ``conversion`` bridges the two.
    output_name: str | None = None
    conversion: DoseConversion | None = None
    batch_yield: int | None = None
    batches: int | None = None
    is_probabilistic: bool = False
    # Of a drop. None when the wiki doesn't say.
    drop_kind: DropKind | None = None
    chance: DropChance | None = None
    price: ItemPrice | None = None
    # Coins each. Other currencies appear only in price_text, as they cannot be compared.
    unit_cost: int | None = None
    price_text: str | None = None
    total_cost_gp: int | None = None
    risk: Risk = Field(default_factory=lambda: Risk(level="none_known"))
    teammates: list[TeammateCapability] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    evidence: Evidence


class ItemNode(View):
    item: str
    page: str | None
    # None when it depends on luck, as with items bought to be disassembled.
    quantity: int | None
    state: NodeState
    status: Status
    tradeable: bool | None = None
    routes: list[Route] = Field(default_factory=list)
    # What this account can't use yet, each with what it lacks. Never left out in favour of others.
    blocked_routes: list[Route] = Field(default_factory=list)
    hidden_routes: int = 0
    # Cheapest fully priced way to end up with the quantity, or None if any price is missing.
    best_cost_gp: int | None = None


class CraftVsBuy(BaseModel):
    buy_gp: int | None
    craft_gp: int | None
    cheaper: Literal["buy", "craft", "equal"] | None
    missing_prices: list[str]


class Coverage(BaseModel):
    """Which wiki sources back this answer, so gaps read as gaps and not as "impossible"."""

    complete: list[str]
    partial: list[str]
    missing: list[str]


class AcquisitionResult(BaseModel):
    root: ItemNode
    suppressed: list[str]
    craft_vs_buy: CraftVsBuy | None
    teammate_can_craft: bool
    nodes_used: int
    truncated: bool
    coverage: Coverage


Route.model_rebuild()


@dataclass
class _Budget:
    limit: int
    used: int = 0
    exhausted: bool = False

    def take(self) -> bool:
        if self.used >= self.limit:
            self.exhausted = True
            return False
        self.used += 1
        return True


@dataclass
class _Item:
    # The exact variant, e.g. "Super restore (4)" on the page "Super restore".
    name: str
    page: str | None
    item_id: int | None
    is_members_only: bool | None
    tradeable: bool | None
    known: bool
    # Every differently named item on the page, this one included -> its variant label.
    variants: dict[str, str | None] = field(default_factory=dict)

    @property
    def names(self) -> tuple[str, ...]:
        """What data about exactly this item may call it. The page's name is only as good when
        there is nothing else on the page it could mean."""
        page = self.page if len(self.variants) <= 1 else None
        return tuple(dict.fromkeys(filter(None, (self.name, page))))

    @property
    def path_names(self) -> tuple[str, ...]:
        """For the cycle guard, which works per page."""
        return tuple(dict.fromkeys(filter(None, (self.name, self.page))))


class _NodeKind(NamedTuple):
    """What goes into one route: the same rocks, but not both safe ones and dangerous ones."""

    skill: str
    page: str
    is_wild: bool


@dataclass(frozen=True)
class _Node:
    """One place with a rock, fishing spot or hotspot that gives the item."""

    row: sqlite3.Row
    place: PlaceRef
    level: int | None
    # To get there, apart from the level.
    requirements: list[Requirement]
    notes: list[str]

    @property
    def status(self) -> Status:
        return req.worst(requirement.status for requirement in self.requirements)


@dataclass
class _Pending:
    node: ItemNode
    # Pages on the path from the root to this node: what a cycle would revisit.
    ancestors: frozenset[str]
    depth: int = field(default=0)


def _bool(value: int | None) -> bool | None:
    return None if value is None else bool(value)


def _int(text: Any) -> int | None:
    """A whole number, or None for blanks, ranges and prose."""
    cleaned = str(text if text is not None else "").replace(",", "").strip()
    return int(cleaned) if cleaned.isdigit() else None


_NOT_SOLD = frozenset({"not", "no", "n/a", "not sold"})


def _whole_coins(text: str) -> int | None:
    """Shop prices may be fractional averages; round up so a cost is never understated."""
    try:
        return math.ceil(float(text.replace(",", "")))
    except ValueError:
        return None


def _grouped(rows: Iterable[sqlite3.Row], column: str) -> dict[str, list[sqlite3.Row]]:
    groups: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        groups.setdefault(row[column], []).append(row)
    return groups


def _strip_links(text: str) -> str:
    return re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", text)


def _evidence(source: str, page: str, section: str = "") -> Evidence:
    return Evidence(source=source, page=page, url=wiki_url(page, section))


def _needs(row: sqlite3.Row) -> list[Need]:
    return [Need.model_validate(need) for need in json.loads(row["needs_json"])]


def whereabouts(row: sqlite3.Row) -> Whereabouts:
    """Of a spawn or a resource node."""
    return Whereabouts(
        row["location"],
        row["location_page"],
        x=row["x"],
        y=row["y"],
        plane=row["plane"],
        map_id=row["map_id"],
    )


def node_access(
    regions: Regions, row: sqlite3.Row, place: PlaceRef, account: Account
) -> tuple[list[Requirement], list[str]]:
    page = place.page if place.is_inside else None
    access = regions.access(account, page, row["league_region"])
    is_members_only = row["is_members_only"]
    if is_members_only is None and place.page:
        around = next(regions.around(place.page), None)
        is_members_only = around["is_members_only"] if around else None
    needs = [req.check(need, account) for need in _needs(row)]
    if membership := req.membership(_bool(is_members_only), account):
        needs.insert(0, membership)
    return req.without_repeats([*needs, *access.requirements]), access.notes


def is_wilderness(
    regions: Regions, place: PlaceRef, league_region: str | None, name: str = ""
) -> bool:
    """What is only near a place in the Wilderness counts as well, unless the wiki gives the
    region that it is in. When in doubt, a warning is the lesser harm."""
    page = place.page if place.is_inside or not league_region else None
    if regions.is_wilderness(page, league_region):
        return True
    said = "wilderness" in f"{place.text} {name}".casefold()
    return said and not regions.is_listed_as_safe(page)


def fishing_level(row: sqlite3.Row) -> int | None:
    _, levels = _drop_kind(_json_dict(row["drop_json"]), row["source_page"])
    return levels.get("Fishing")


def _level_not_listed(skill: str) -> Requirement:
    return Requirement(kind="other", label=f"{skill} level not listed", status=Status.UNKNOWN)


class AcquisitionResolver:
    def __init__(
        self, knowledge: Database, clock: Clock = utcnow, travel: TravelResolver | None = None
    ) -> None:
        self._db = knowledge
        self._clock = clock
        self._travel = travel or TravelResolver(knowledge)

    def resolve(
        self,
        ctx: AccountContext,
        item: str,
        quantity: int = 1,
        *,
        max_nodes: int = DEFAULT_MAX_NODES,
        ancestors: Iterable[str] = (),
    ) -> AcquisitionResult:
        """``ancestors`` keeps the cycle guard intact when a client expands a node lazily."""
        with self._db.read() as conn:
            search = _Search(conn, ctx, self._clock(), _Budget(max_nodes))
            root = search.run(item, quantity, frozenset(normalise_name(a) for a in ancestors))
            search.add_travel(root, self._travel, self._clock)
            coverage = _coverage(conn)
        crafts = [r for r in root.blocked_routes if r.method in _MADE]
        return AcquisitionResult(
            root=root,
            suppressed=search.suppressed,
            craft_vs_buy=_craft_vs_buy(root) if ctx.policy.ge_policy is GePolicy.FULL else None,
            teammate_can_craft=any(
                mate.status is Status.MET for route in crafts for mate in route.teammates
            ),
            nodes_used=search.budget.used,
            truncated=search.budget.exhausted,
            coverage=coverage,
        )


_MADE: tuple[Method, ...] = ("craft", "gather")


class _Search:
    def __init__(
        self, conn: sqlite3.Connection, ctx: AccountContext, now: datetime, budget: _Budget
    ) -> None:
        self.conn = conn
        self.account = ctx.account
        self.policy: AccountPolicy = ctx.policy
        self.teammates = ctx.teammates if self.policy.has_transfer_group else []
        self.now = now
        self.budget = budget
        self.suppressed: list[str] = []
        self.regions = Regions(conn)
        # What was asked of the database, and its answer. A tree has the same ingredients, shops
        # and monsters many times over, and nothing changes while it is being made.
        self._answers: dict[tuple[str, tuple[Any, ...]], list[sqlite3.Row]] = {}
        self._shops: dict[str, list[sqlite3.Row]] | None = None
        self._monsters: dict[str, list[sqlite3.Row]] = {}
        # Where each route leads, by its ``id``.
        self._whereabouts: dict[int, Whereabouts] = {}
        self._queue: deque[_Pending] = deque()

    def run(self, item: str, quantity: int, ancestors: frozenset[str]) -> ItemNode:
        root = self._enqueue(item, quantity, ancestors, depth=0)
        while self._queue:
            self._expand(self._queue.popleft())
        self._evaluate(root, is_root=True)
        return root

    # ------------------------------------------------------------------ pass 1: expand

    def _enqueue(
        self, name: str, quantity: int | None, ancestors: frozenset[str], depth: int
    ) -> ItemNode:
        node = ItemNode(
            item=name, page=None, quantity=quantity, state="resolved", status=Status.UNKNOWN
        )
        if normalise_name(name) in ancestors:
            node.state, node.status = "cycle", Status.UNMET
        elif not self.budget.take():
            node.state = "budget_exhausted"
        else:
            self._queue.append(_Pending(node, ancestors, depth))
        return node

    def _expand(self, pending: _Pending) -> None:
        node = pending.node
        item = self._load_item(node.item)
        node.item, node.page, node.tradeable = item.name, item.page, item.tradeable
        path = pending.ancestors | {normalise_name(name) for name in item.path_names}
        if item.page and normalise_name(item.page) in pending.ancestors:
            node.state, node.status = "cycle", Status.UNMET
            return

        def need(name: str, quantity: int | None) -> ItemNode:
            return self._enqueue(name, quantity, path, pending.depth + 1)

        cap = MAX_ROUTES_ROOT if pending.depth == 0 else MAX_ROUTES_NESTED
        gathered = self._gather_routes(item)
        grown = self._farming_routes(item, need)
        routes = [
            *self._ge_routes(item, node.quantity, is_root=pending.depth == 0),
            *self._limit(node, self._spawn_routes(item, node.quantity), min(cap, MAX_SPAWNS)),
            *self._limit(node, self._shop_routes(item, node.quantity), cap),
            *self._limit(node, gathered, cap),
            *grown,
            *self._craft_routes(item, node.quantity, need),
            *self._disassembly_routes(item, need),
            *self._limit(node, self._drop_routes(item, gathered, grown), cap),
        ]
        if item.known and (gate := req.membership(item.is_members_only, self.account)):
            for route in routes:
                others = [r for r in route.requirements if r.kind != "membership"]
                own = [r for r in route.requirements if r.kind == "membership"]
                strictest = max([gate, *own], key=lambda r: r.status is Status.UNMET)
                route.requirements = [strictest, *others]
        node.routes = routes
        if not routes:
            node.state = "no_known_source"

    def _limit(self, node: ItemNode, routes: list[Route], cap: int) -> list[Route]:
        """Trim long lists of interchangeable leaves, but only after checking eligibility.

        What needs an unlock has room of its own, so that it is there however much else there is.
        """
        for route in routes:
            route.status = req.worst(r.status for r in route.requirements)
        routes.sort(key=self._rank)
        usable = [route for route in routes if route.status is not Status.UNMET]
        locked = [route for route in routes if route.status is Status.UNMET]
        kept = [*usable[:cap], *locked[: min(cap, MAX_LOCKED)]]
        node.hidden_routes += len(routes) - len(kept)
        return kept

    def _load_item(self, name: str) -> _Item:
        found = self._rows(
            "SELECT * FROM items WHERE item_name = ? OR page_name = ? COLLATE NOCASE"
            " ORDER BY item_name = ? DESC, id LIMIT 1",
            *(name, name, name),
        )
        if not found:
            return _Item(name, None, None, None, None, known=False)
        (row,) = found
        ids = json.loads(row["item_ids_json"])
        siblings = self._rows(
            "SELECT item_name, variant FROM items WHERE page_name = ? ORDER BY id",
            row["page_name"],
        )
        return _Item(
            # Asked for by page: the answer is about one named variant, and says which.
            name=row["item_name"],
            page=row["page_name"],
            item_id=ids[0] if ids else None,
            is_members_only=_bool(row["is_members_only"]),
            tradeable=_bool(row["tradeable"]),
            known=True,
            variants={sibling["item_name"]: sibling["variant"] for sibling in siblings},
        )

    # -- sources

    def _ge_routes(self, item: _Item, quantity: int | None, *, is_root: bool) -> list[Route]:
        if not item.known or item.tradeable is False:
            return []
        if not self.policy.may_buy_on_ge(item.name):
            if is_root:
                mode = self.policy.account_mode.value.replace("_", " ")
                self.suppressed.append(f"Grand Exchange purchase: not available to {mode} accounts")
            return []
        price = (
            lookup_price(self.conn, item.item_id, self.now) if item.item_id is not None else None
        )
        unit = price.instant_buy if price else None
        notes = []
        if unit is None:
            notes.append("No instant-buy price on record, so the cost is unknown")
        elif price and price.is_stale:
            notes.append("Prices could not be refreshed recently")
        if self.policy.is_ironman:
            notes.append("Bonds are an exception to the ironman trade restriction")
        requirements = []
        if item.tradeable is None:
            requirements.append(
                Requirement(
                    kind="other", label="Tradeable? (wiki does not say)", status=Status.UNKNOWN
                )
            )
        return [
            Route(
                method="ge",
                title="Buy on the Grand Exchange",
                status=Status.UNKNOWN,
                requirements=requirements,
                price=price,
                unit_cost=unit,
                total_cost_gp=_times(unit, quantity),
                notes=notes,
                evidence=_evidence("RS3 real-time prices", item.page or item.name),
            )
        ]

    def _spawn_routes(self, item: _Item, quantity: int | None) -> list[Route]:
        rows = self._rows(
            "SELECT * FROM item_spawns WHERE page_name = ? ORDER BY id", item.page or item.name
        )
        routes = []
        for row in rows:
            # The wiki names the variant that lies there, if the page has several. What it calls
            # something else altogether is a slip where there is only one that it can be.
            is_this = any(_same_name(name, row["item_name"]) for name in item.names)
            if not is_this and any(_same_name(name, row["item_name"]) for name in item.variants):
                continue
            place = PlaceRef(row["location"], row["location_page"], bool(row["is_inside"]))
            access = self._access(place, row["league_region"])
            count = row["spawn_count"]
            notes = [row["note"], *access.notes]
            if not is_this and len(item.variants) > 1:
                notes.append("The wiki doesn't say which kind it is")
            if quantity is not None and quantity > count:
                notes.append(f"Only {count} at a time, and then they have to appear again")
            if row["is_inside"] or not row["location_page"]:
                where = f"in {row['location']}"
            else:
                where = f"– {row['location']}"
            route = Route(
                method="spawn",
                title=f"Pick up {where} ({count} {'spawn' if count == 1 else 'spawns'})",
                status=Status.UNKNOWN,
                requirements=self._requirements(
                    self._membership(row["is_members_only"]), _needs(row), access
                ),
                locations=[row["location"]],
                spawn_count=count,
                coords=whereabouts(row).coords,
                risk=self._place_risk(place, row["league_region"]),
                notes=[note for note in notes if note],
                evidence=_evidence("Item spawns", row["page_name"], "Spawns"),
            )
            self._whereabouts[id(route)] = whereabouts(row)
            routes.append(route)
        return routes

    def _shop_routes(self, item: _Item, quantity: int | None) -> list[Route]:
        routes = []
        seen: set[tuple[str, str, str]] = set()
        for row in self._rows_by_name("store_lines", "sold_item", item):
            if row["is_historical"]:
                continue
            currency = _strip_links(", ".join(json.loads(row["store_currency_json"]))) or None
            price = (row["store_sell_price"] or "").strip()
            if price.casefold() in _NOT_SOLD:
                continue  # the shop buys this item from players but does not sell it
            is_coins = currency is not None and currency.casefold() == "coins"
            unit = _whole_coins(price) if is_coins else None
            place, shop = self._shop(row)
            location = place.text
            if (key := (row["page_name"], location, f"{price} {currency}")) in seen:
                continue
            seen.add(key)
            league_region = shop["league_region"] if shop else None
            access = self._access(place, league_region)
            stock = _int(row["store_stock"])
            notes = [_strip_links(row["store_notes"])] if row["store_notes"] else []
            if stock is not None and quantity is not None and quantity > stock:
                notes.append(f"Shop stocks {stock} at a time")
            if row["stock_limitation"]:
                notes.append(_strip_links(row["stock_limitation"]))
            is_members_only = row["is_members_only"]
            if is_members_only is None and shop:
                is_members_only = shop["is_members_only"]
            route = Route(
                method="shop",
                title=row["page_name"] + (f", {location}" if location else ""),
                status=Status.UNKNOWN,
                requirements=self._requirements(self._membership(is_members_only), [], access),
                unit_cost=unit,
                price_text=f"{price} {currency or ''}".strip() if price else None,
                total_cost_gp=_times(unit, quantity),
                risk=self._place_risk(place, league_region, row["page_name"]),
                notes=[*notes, *access.notes],
                evidence=_evidence("Shop stock", row["page_name"]),
            )
            self._whereabouts[id(route)] = Whereabouts(
                location or row["page_name"], place.page, subjects=(row["page_name"],)
            )
            routes.append(route)
        return routes

    def _shop(self, line: sqlite3.Row) -> tuple[PlaceRef, sqlite3.Row | None]:
        """Where the shop of this line is. The line may say it, and otherwise the shop's page."""
        told = parse_place((line["store_location"] or "").removeprefix("N/A"))
        if self._shops is None:
            self._shops = _grouped(self._rows("SELECT * FROM shops ORDER BY id"), "shop_key")
        shops = self._shops.get(normalise_name(line["page_name"]), [])
        # One page can be about a whole chain. The line then says which of them it is of.
        shop = next((row for row in shops if row["location_text"] == told.text), None)
        shop = shop or (shops[0] if len(shops) == 1 or (shops and not told.text) else None)
        if told.page or shop is None:
            return told, shop
        page = PlaceRef(shop["location_text"], shop["location_page"], bool(shop["is_inside"]))
        return (page if not told.text else PlaceRef(told.text, page.page, page.is_inside)), shop

    def _gather_routes(self, item: _Item) -> list[Route]:
        """Those kept by hand, with the places that the wiki knows, and then the rest of those.

        What is in the Wilderness is always a route of its own. As one more place in the list of
        a safe route it would look as safe as the others.
        """
        nodes = self._nodes(item)
        routes = []
        for row in self._rows_by_name("gather_sources", "item_name", item):
            source = json.loads(row["payload_json"])
            needs = [req.skill(s["name"], s["level"], self.account) for s in source["skills"]]
            skills = {skill["name"] for skill in source["skills"]}
            listed: dict[bool, list[str]] = {False: [], True: []}
            for name in source.get("locations", []):
                listed[is_wilderness(self.regions, parse_place(name), None)].append(name)
            for is_wild, locations in listed.items():
                if not locations and (is_wild or listed[True]):
                    continue  # nothing by hand, so what the wiki has gets a route below
                route = Route(
                    method="gather",
                    title=source["title"] + (IN_THE_WILDERNESS if is_wild else ""),
                    status=Status.UNKNOWN,
                    requirements=[*self._membership(source.get("is_members")), *needs],
                    tools=source.get("tools", []),
                    locations=locations,
                    risk=self._wilderness_risk(is_wild),
                    teammates=self._teammates(
                        item, lambda mate, s=source: _gather_needs(s, mate), "gather"
                    ),
                    notes=[source["note"]] if source.get("note") else [],
                    evidence=_evidence("Curated gathering data", source["page"]),
                )
                same = next(
                    (
                        key
                        for key in nodes
                        if key.skill in skills
                        and normalise_name(key.page) == normalise_name(source["page"])
                        and key.is_wild is is_wild
                    ),
                    None,
                )
                self._merge_places(route, self._reachable(nodes.pop(same, []) if same else []))
                routes.append(route)
        return [*routes, *(self._node_route(item, key, found) for key, found in nodes.items())]

    def _nodes(self, item: _Item) -> dict[_NodeKind, list[_Node]]:
        """Rocks, fishing spots and hotspots that give it."""
        found: dict[_NodeKind, list[_Node]] = {}
        for name in item.names:
            for row in self._rows(
                "SELECT * FROM resource_nodes WHERE item_key = ? ORDER BY id",
                normalise_name(name),
            ):
                if row["skill"] != "Fishing" and _same_name(name, row["item_name"]):
                    self._add_node(found, row, row["level"])
        # A fishing spot's fish are among the wiki's drops.
        for name in item.names:
            for row in self._rows(
                "SELECT n.*, d.drop_json FROM drops d JOIN resource_nodes n"
                " ON n.source_page = d.page_name AND n.skill = 'Fishing'"
                " WHERE d.item_name = ? ORDER BY n.id",
                name,
            ):
                self._add_node(found, row, fishing_level(row))
        return found

    def _add_node(
        self, found: dict[_NodeKind, list[_Node]], row: sqlite3.Row, level: int | None
    ) -> None:
        place = PlaceRef(row["location"], row["location_page"], bool(row["is_inside"]))
        is_wild = is_wilderness(self.regions, place, row["league_region"])
        nodes = found.setdefault(_NodeKind(row["skill"], row["source_page"], is_wild), [])
        if any(node.place.text == place.text for node in nodes):
            return
        needs, notes = node_access(self.regions, row, place, self.account)
        nodes.append(_Node(row, place, level, needs, notes))

    @staticmethod
    def _reachable(nodes: list[_Node]) -> list[_Node]:
        """The most certain ones first."""
        certainty = [Status.MET, Status.UNKNOWN, Status.UNMET]
        return sorted(nodes, key=lambda node: certainty.index(node.status))

    def _merge_places(self, route: Route, nodes: list[_Node]) -> None:
        """Add the wiki's places to those kept by hand, which are the handiest and stay first."""
        listed = [normalise_name(place) for place in route.locations]
        open_to_all = [node for node in nodes if node.status is Status.MET]
        for node in open_to_all:
            key = normalise_name(node.place.text)
            is_listed = any(_is_within(key, name) for name in listed)
            if len(route.locations) < MAX_LOCATIONS and not is_listed:
                route.locations = [*route.locations, node.place.text]
        first = listed[0] if listed else ""
        known = next((n for n in nodes if _is_within(normalise_name(n.place.text), first)), None)
        if known or (open_to_all and not listed):
            self._whereabouts[id(route)] = whereabouts((known or open_to_all[0]).row)
        elif listed:
            self._whereabouts[id(route)] = Whereabouts(route.locations[0])

    def _node_route(self, item: _Item, kind_of: _NodeKind, nodes: list[_Node]) -> Route:
        skill, page, is_wild = kind_of.skill, kind_of.page, kind_of.is_wild
        nodes = self._reachable(nodes)
        best = nodes[0]
        alike = [node for node in nodes if node.status is best.status]
        notes = [*best.notes]
        if best.row["notes"] and skill == "Mining":
            notes.append(f"{best.row['notes']} at {best.place.text}")
        if locked := len(nodes) - len(alike):
            notes.append(f"{locked} more {'place needs' if locked == 1 else 'places need'} more")
        level = best.level

        def needs(account: Account) -> list[Requirement]:
            access = (
                best.requirements
                if account is self.account
                else node_access(self.regions, best.row, best.place, account)[0]
            )
            check = req.skill(skill, level, account) if level else _level_not_listed(skill)
            return req.without_repeats([*access, check])

        kind = page.partition(" (")[2].rstrip(")")
        verb = {"Mining": "Mine", "Archaeology": "Excavate"}.get(skill, "Fish at")
        title = f"{verb} {page}"
        if skill == "Fishing":
            title = f"Fish for {item.name}" + (f" ({kind})" if kind else "")
        route = Route(
            method="gather",
            title=title + (IN_THE_WILDERNESS if is_wild else ""),
            status=Status.UNKNOWN,
            requirements=needs(self.account),
            locations=[node.place.text for node in alike if node.place.text][:MAX_LOCATIONS],
            risk=self._wilderness_risk(is_wild),
            teammates=self._teammates(item, needs, "gather"),
            notes=notes,
            evidence=_evidence("Resource locations", page),
        )
        if best.place.text:
            self._whereabouts[id(route)] = whereabouts(best.row)
        return route

    def _farming_routes(
        self, item: _Item, need: Callable[[str, int | None], ItemNode]
    ) -> list[Route]:
        routes = []
        seen: set[tuple[str, str | None]] = set()
        for name in item.names:
            for row in self._rows(
                "SELECT * FROM farming_crops WHERE crop_key = ? ORDER BY level, id",
                normalise_name(name),
            ):
                key = (row["seed_name"], row["patch_type"])
                if key in seen or not _same_name(name, row["crop_name"]):
                    continue
                seen.add(key)
                level = row["level"]

                def needs(account: Account, level: int | None = level) -> list[Requirement]:
                    membership = req.membership(True, account)
                    return [
                        *([membership] if membership else []),
                        req.skill("Farming", level, account)
                        if level
                        else _level_not_listed("Farming"),
                    ]

                notes = [f"Yields {row['yield_text']} per harvest"] if row["yield_text"] else []
                routes.append(
                    Route(
                        method="gather",
                        title=f"Grow {item.name} (Farming)",
                        status=Status.UNKNOWN,
                        requirements=needs(self.account),
                        # One patch takes one or a few, and nobody can say how much it will give.
                        inputs=[need(row["seed_name"], None)],
                        facility=row["patch_type"],
                        teammates=self._teammates(item, needs, "grow"),
                        notes=notes,
                        evidence=_evidence("Farming", row["page_name"]),
                    )
                )
        return routes

    def _craft_routes(
        self, item: _Item, quantity: int | None, need: Callable[[str, int | None], ItemNode]
    ) -> list[Route]:
        routes = []
        for row, output, conversion in self._recipes(item, quantity):
            production = _json_dict(row["production_json"])
            materials = production.get("materials") or [
                {"name": name} for name in json.loads(row["uses_material_json"])
            ]
            if not materials:
                continue
            made = conversion.from_quantity if conversion else quantity
            batch_yield = _int(output.get("quantity"))
            batches = None if made is None else math.ceil(made / (batch_yield or 1))
            output_name = conversion.from_item if conversion else item.name
            notes = []
            if batch_yield is None:
                notes.append("Yield per batch is not listed; one is assumed")
            if conversion:
                notes.append(f"Then decant: {conversion.ratio}")
            inputs = []
            for material in materials:
                name = material.get("name") or material.get("page")
                per_batch = _int(material.get("quantity")) if "quantity" in material else 1
                if name:
                    inputs.append(need(name, _times(per_batch, batches)))
            method = production.get("method") or production.get("process") or ""
            routes.append(
                Route(
                    method="craft",
                    title=_craft_title(output_name, method, production),
                    status=Status.UNKNOWN,
                    requirements=_craft_needs(row, production, self.account),
                    inputs=inputs,
                    tools=json.loads(row["uses_tool_json"]),
                    facility=production.get("facility")
                    or ", ".join(json.loads(row["uses_facility_json"]))
                    or None,
                    output_name=output_name,
                    conversion=conversion,
                    batch_yield=batch_yield,
                    batches=batches,
                    teammates=self._teammates(
                        item, lambda mate, r=row, p=production: _craft_needs(r, p, mate)
                    ),
                    notes=notes,
                    evidence=_evidence("Recipe", row["page_name"]),
                )
            )
        return routes

    def _recipes(
        self, item: _Item, quantity: int | None
    ) -> Iterator[tuple[sqlite3.Row, dict[str, Any], DoseConversion | None]]:
        """Recipes that make exactly this item, then those that make it after decanting."""
        used: set[int] = set()
        for row in self._recipe_rows(item.names):
            output = _matching_output(_json_dict(row["production_json"]), item)
            if output is not None:
                used.add(row["id"])
                yield row, output, None
        for other, from_doses, to_doses in _decantable(item):
            source = _Item(other, item.page, None, None, None, True, item.variants)
            for row in self._recipe_rows((other,)):
                production = _json_dict(row["production_json"])
                output = _matching_output(production, source)
                # Other things come in numbered variants too, such as charged jewellery. Only
                # potions, which take Herblore, can be poured from one flask into another.
                if row["id"] in used or output is None or not _uses_herblore(row, production):
                    continue
                used.add(row["id"])
                yield row, output, DoseConversion.plan(other, from_doses, to_doses, quantity)

    def _recipe_rows(self, names: tuple[str, ...]) -> list[sqlite3.Row]:
        marks = ",".join("?" * len(names))
        return self._rows(
            "SELECT * FROM recipes WHERE id IN"
            f" (SELECT recipe_id FROM recipe_outputs WHERE output_name IN ({marks}))"
            " ORDER BY sequence IS NULL, sequence, id",
            *names,
        )

    def _disassembly_routes(
        self, item: _Item, need: Callable[[str, int | None], ItemNode]
    ) -> list[Route]:
        rows = self._rows(
            "SELECT d.*, m.share, m.is_special FROM disassembly_materials m"
            " JOIN disassembly d ON d.id = m.disassembly_id WHERE m.material = ?"
            " ORDER BY m.is_special DESC, m.share IS NULL, m.share DESC, d.level, d.name LIMIT ?",
            *(item.name, MAX_DISASSEMBLY_SOURCES),
        )
        routes = []
        for row in rows:
            rolls = _int(json.loads(row["payload_json"] or "{}").get("mat_quantity"))
            share = row["share"]
            chance = "Share not listed" if share is None else f"{share:.1%} of each material roll"
            routes.append(
                Route(
                    method="disassembly",
                    title=f"Disassemble {row['name']}",
                    status=Status.UNKNOWN,
                    requirements=[
                        *self._membership(True),
                        *(
                            req.skill(name, level, self.account)
                            for name, level in INVENTION_PREREQUISITES
                        ),
                    ],
                    inputs=[need(row["name"], None)],
                    is_probabilistic=True,
                    chance=DropChance(
                        rarity=chance, quantity=f"{rolls} rolls per item" if rolls else ""
                    ),
                    notes=["Before junk, which falls as Invention level rises"]
                    + (
                        [f"Uses {row['required_quantity']} at a time"]
                        if (row["required_quantity"] or 1) > 1
                        else []
                    ),
                    evidence=_evidence("Disassembly", row["page_name"]),
                )
            )
        return routes

    def _drop_routes(self, item: _Item, gathered: list[Route], grown: list[Route]) -> list[Route]:
        """The first two are the routes already there. The wiki has a rock's ore as its drop too,
        and a crop as that of the plant, which goes by a name of its own: "Dwellberry bush"."""
        already = {normalise_name(route.evidence.page) for route in gathered}
        crops = [
            {"Farming": need.level}
            for route in grown
            for need in route.requirements
            if need.skill == "Farming"
        ]
        seen: set[tuple[str, str, str]] = set()
        monsters: dict[str, tuple[list[Requirement], Risk] | None] = {}
        routes = []
        drops = self._rows_by_name("drops", "item_name", item)
        self._look_up_monsters({row["page_name"] for row in drops})
        for row in drops:
            drop = json.loads(row["drop_json"] or "{}")
            page = row["page_name"]
            monster = drop.get("Dropped from") or page
            if _is_historical(monster) or _is_historical(page) or normalise_name(page) in already:
                continue
            kind, levels = _drop_kind(drop, page)
            if kind == "gathering" and levels in crops:
                continue
            chance = DropChance(
                rarity=str(drop.get("Rarity") or "Unknown"),
                quantity=str(drop.get("Drop Quantity") or ""),
                from_rare_drop_table=bool(row["rare_drop_table"]),
            )
            key = (monster, chance.rarity, chance.quantity)
            if key in seen:
                continue
            seen.add(key)
            if page not in monsters:
                monsters[page] = self._monster(page)
            needs, risk = monsters[page] or self._no_monster(page, kind, levels)
            routes.append(
                Route(
                    method="drop",
                    title=monster.split("#", 1)[0],
                    status=Status.UNKNOWN,
                    requirements=list(needs),
                    is_probabilistic=True,
                    drop_kind=kind,
                    chance=chance,
                    risk=risk.model_copy(),
                    evidence=_evidence("Drop table", page),
                )
            )
        return routes

    def _no_monster(
        self, page: str, kind: DropKind | None, levels: dict[str, int]
    ) -> tuple[list[Requirement], Risk]:
        """For a source without combat data. That is only a worry if there is a fight."""
        needs = self._membership(None)
        needs += [req.skill(skill, level, self.account) for skill, level in levels.items()]
        if not levels:
            needs.append(
                Requirement(kind="other", label="Requirements not on record", status=Status.UNKNOWN)
            )
        if "wilderness" in page.casefold():
            return needs, self._risk("dangerous", "In the Wilderness")
        if kind in ("gathering", "loot"):
            return needs, Risk(level="none_known")
        return needs, self._risk("unknown", "No combat data for this source")

    def _look_up_monsters(self, pages: set[str]) -> None:
        """All of an item's at once: hundreds of them drop some runes."""
        for some in chunked(sorted(pages - self._monsters.keys()), MAX_SQL_NAMES):
            marks = ",".join("?" * len(some))
            rows = self._rows(
                "SELECT page_name, combat_level, slayer_level, is_members_only FROM monsters"
                f" WHERE page_name IN ({marks})",
                *some,
            )
            found = _grouped(rows, "page_name")
            self._monsters |= {page: found.get(page, []) for page in some}

    def _monster(self, page: str) -> tuple[list[Requirement], Risk] | None:
        """None if it isn't one that is known here."""
        rows = self._monsters[page]
        if not rows:
            return None
        flags = {_bool(r["is_members_only"]) for r in rows}
        # Killable by a free player if any version of it is free-to-play.
        needs = self._membership(False if False in flags else None if None in flags else True)
        slayer = min((r["slayer_level"] or 1 for r in rows), default=1)
        if slayer > 1:
            needs.append(req.skill("Slayer", slayer, self.account))
        levels = [r["combat_level"] for r in rows if r["combat_level"] is not None]
        if not levels:
            return needs, self._risk("unknown", "Combat level not listed")
        top = max(levels)
        level: RiskLevel = "dangerous" if top >= DANGEROUS_COMBAT_LEVEL else "elevated"
        return needs, self._risk(level, f"Combat, up to level {top}")

    # -- helpers

    def _rows(self, query: str, *values: Any) -> list[sqlite3.Row]:
        """The answer to it, which is only looked up once."""
        if (query, values) not in self._answers:
            self._answers[query, values] = self.conn.execute(query, values).fetchall()
        return self._answers[query, values]

    def _rows_by_name(self, table: str, column: str, item: _Item) -> list[sqlite3.Row]:
        # Shops and drops name the exact variant when the wiki distinguishes one.
        for name in item.names:
            if rows := self._rows(f"SELECT * FROM {table} WHERE {column} = ? ORDER BY id", name):
                return rows
        return []

    def _access(self, place: PlaceRef, league_region: str | None) -> Access:
        """What it takes to get there. Being near a place says nothing about that, but the region
        that it is in still does."""
        page = place.page if place.is_inside else None
        return self.regions.access(self.account, page, league_region)

    def _requirements(
        self, membership: list[Requirement], needs: list[Need], access: Access
    ) -> list[Requirement]:
        own = [req.check(need, self.account) for need in needs]
        return req.without_repeats([*membership, *own, *access.requirements])

    def _place_risk(self, place: PlaceRef, league_region: str | None, name: str = "") -> Risk:
        return self._wilderness_risk(is_wilderness(self.regions, place, league_region, name))

    def _wilderness_risk(self, is_wild: bool) -> Risk:
        return self._risk("dangerous", "In the Wilderness") if is_wild else Risk(level="none_known")

    def add_travel(self, root: ItemNode, travel: TravelResolver, clock: Clock) -> None:
        """Only here, as working it out for every ingredient's sources would take a while."""
        routes = [r for r in [*root.routes, *root.blocked_routes] if id(r) in self._whereabouts]
        if not routes:
            return
        nearest = NearestTravel(self.conn, self.account, travel, self.regions, clock)
        for route in routes:
            route.nearest_travel = nearest.to(self._whereabouts[id(route)])

    def _membership(self, needed: int | bool | None) -> list[Requirement]:
        requirement = req.membership(None if needed is None else bool(needed), self.account)
        return [requirement] if requirement else []

    def _risk(self, level: RiskLevel, reason: str) -> Risk:
        return Risk(
            level=level,
            reasons=[reason],
            warn=self.policy.warn_dangerous and level != "none_known",
        )

    def _teammates(
        self,
        item: _Item,
        needs: Callable[[Account], list[Requirement]],
        action: Literal["make", "grow", "gather"] = "make",
    ) -> list[TeammateCapability]:
        if item.tradeable is False:
            return []
        found = []
        for mate in self.teammates:
            requirements = needs(mate)
            if gate := req.membership(item.is_members_only, mate):
                requirements.append(gate)
            status = req.worst(r.status for r in requirements)
            if status is Status.UNMET:
                continue
            skills = [
                f"{mate.skill_level(r.skill)} {r.skill}"
                for r in requirements
                if r.skill and mate.skill_level(r.skill) is not None
            ]
            otherwise = (
                "It takes nothing special"
                if status is Status.MET
                else "Not enough synced data to be sure"
            )
            found.append(
                TeammateCapability(
                    account_id=mate.id,
                    action=action,
                    rsn=mate.rsn,
                    status=status,
                    summary=", ".join(skills) or otherwise,
                )
            )
        return found

    # ---------------------------------------------------------------- pass 2: evaluate

    def _evaluate(self, node: ItemNode, *, is_root: bool = False) -> None:
        if node.state != "resolved":
            return
        for route in node.routes:
            for child in route.inputs:
                self._evaluate(child)
            self._evaluate_route(route)
        ranked = sorted(node.routes, key=self._rank)
        node.status = req.best(route.status for route in ranked)
        node.routes = [route for route in ranked if route.status is not Status.UNMET]
        blocked = [route for route in ranked if route.status is Status.UNMET]
        blocked.sort(
            key=lambda r: (
                r.risk.level == "dangerous",
                not any(t.status is Status.MET for t in r.teammates),
            )
        )
        node.blocked_routes = blocked if is_root else blocked[:MAX_ROUTES_NESTED]
        costs = [r.total_cost_gp for r in node.routes if r.total_cost_gp is not None]
        node.best_cost_gp = min(costs, default=None)

    def _evaluate_route(self, route: Route) -> None:
        route.status = req.worst(
            [*(r.status for r in route.requirements), *(child.status for child in route.inputs)]
        )
        route.blocked_by = [
            self._lacking(r) for r in route.requirements if r.status is Status.UNMET
        ]
        # We check teammates' own unlocks, not their ingredients. A missing ingredient
        # or unsynced level alone is no reason to suggest handing this off.
        if not route.blocked_by and route.status is not Status.UNKNOWN:
            route.teammates = []
        for child in route.inputs:
            if child.state == "cycle":
                route.blocked_by.append(f"Circular: {child.item} is what is being made")
            elif child.status is Status.UNMET:
                route.blocked_by.append(f"No available way to get {child.item}")
        if route.method == "craft":
            costs = [child.best_cost_gp for child in route.inputs]
            route.total_cost_gp = (
                None if any(c is None for c in costs) else sum(c for c in costs if c is not None)
            )
        for child in route.inputs:
            # The ingredient is as risky as the route this account would actually take.
            if child.routes and child.routes[0].risk.level != "none_known":
                inherited = child.routes[0].risk
                reasons = [f"{child.item}: {reason}" for reason in inherited.reasons]
                worst = max(route.risk.level, inherited.level, key=_RISK_ORDER.__getitem__)
                route.risk = Risk(
                    level=worst,
                    reasons=route.risk.reasons + reasons,
                    warn=route.risk.warn or inherited.warn,
                )

    def _lacking(self, requirement: Requirement) -> str:
        level = self.account.skill_level(requirement.skill) if requirement.skill else None
        return requirement.label + (f" (you have {level})" if level is not None else "")

    def _rank(self, route: Route) -> tuple[Any, ...]:
        order = _IRONMAN_ORDER if self.policy.is_ironman else _MAIN_ORDER
        tier: float = order[route.method]
        if route.unit_cost is None and route.method in ("ge", "shop"):
            tier = order["shop"] + 0.5  # an unknown price can't outrank a known one
        is_spawn = route.method == "spawn"
        if is_spawn and (route.status is Status.UNKNOWN or route.risk.level != "none_known"):
            tier = order["shop"] + 0.25  # free, but a shop is there for certain, and safe
        chance = _probability(route.chance.rarity) if route.chance else None
        return (
            route.status is Status.UNMET,
            # A free Wilderness pickup shouldn't beat a safe mine, even on a main.
            route.risk.level == "dangerous",
            tier,
            # Within a method, proven beats unproven. Across methods it doesn't: an account
            # that was never synced should still be told to craft before farming a rare drop.
            route.status is not Status.MET,
            _RISK_ORDER[route.risk.level] if self.policy.warn_dangerous or is_spawn else 0,
            -(chance or 0.0),
            -(route.spawn_count or 0),
            route.total_cost_gp is None,
            route.total_cost_gp or 0,
            len(route.inputs),
            route.title,
        )


def _is_within(place: str, listed: str) -> bool:
    """Whether a place kept by hand is this one, perhaps with more said about it. The words may
    be in another order: "Wilderness (level 9) south-west mine"."""
    return place in listed or sorted(place.split()) == sorted(listed.split())


def _times(unit: int | None, quantity: int | None) -> int | None:
    return None if unit is None or quantity is None else unit * quantity


def _probability(rarity: str) -> float | None:
    if rarity.casefold() == "always":
        return 1.0
    match = re.match(r"^([\d.,]+)\s*/\s*([\d.,]+)", rarity)
    if match:
        numerator, denominator = (float(g.replace(",", "")) for g in match.groups())
        return numerator / denominator if denominator else None
    words = {"common": 1e-1, "uncommon": 1e-2, "rare": 1e-3, "very rare": 1e-4}
    return words.get(rarity.casefold())


# "Soldier (historical)", "WildyWyrm (2011, historical)": what it was before it was changed or
# removed. A page can also have an old version beside the current one: "Mystery box#Historical".
_HISTORICAL = re.compile(r"\([^()]*\bhistorical\)|#historical\b", re.IGNORECASE)
# For rows that don't say what kind of drop they are. The last word tells: a "Rock crab" fights
# back.
_SCENERY = re.compile(
    r"^divine .*|(?:^|.* )(?:rocks?|trees?|chests?|stalls?|crates?|geodes?|fishing spots?"
    r"|impling jars?)$",
    re.IGNORECASE,
)


def _is_historical(name: str) -> bool:
    return _HISTORICAL.search(name) is not None


def _drop_kind(drop: dict[str, Any], page: str) -> tuple[DropKind | None, dict[str, int]]:
    """What kind of drop it is, and the skill levels it takes if there is no fight.

    The wiki lists the kinds, and beside each its levels: one for every variant of the source.
    """
    kinds, levels = drop.get("Drop type"), drop.get("Drop level")
    kinds = [str(kind).casefold() for kind in kinds] if isinstance(kinds, list) else []
    if not kinds:
        name, _, detail = page.partition(" (")
        is_scenery = _SCENERY.match(name) and not detail.casefold().startswith("monster")
        return ("loot" if is_scenery else None), {}
    if not COMBAT_DROPS.isdisjoint(kinds):
        return "combat", {}
    needed = {}
    for kind, listed in zip(kinds, levels if isinstance(levels, list) else [], strict=False):
        numbers = [n for n in listed if isinstance(n, int)] if isinstance(listed, list) else []
        if numbers and (skill := canonical_skill(kind)):
            needed[skill] = min(numbers)
    gathered = {kind for kind in kinds if canonical_skill(kind) in GATHERING_SKILLS}
    if not LOOT_DROPS.issuperset(set(kinds) - gathered):
        return None, needed  # nobody knows what the wiki means by it, so it may be a fight
    return ("gathering" if gathered else "loot"), needed


def _json_dict(text: str | None) -> dict[str, Any]:
    value = json.loads(text or "{}")
    return value if isinstance(value, dict) else {}


def _same_name(left: str, right: str | None) -> bool:
    """Stricter than ``normalise_name``, for which "Weapon poison+" and "++" are the same."""

    def key(name: str) -> str:
        return " ".join(name.replace("’", "'").split()).casefold()

    return right is not None and key(left) == key(right)


def _matching_output(production: dict[str, Any], item: _Item) -> dict[str, Any] | None:
    """The output that is this very item, or None if the recipe makes something else."""
    outputs = [o for o in production.get("outputs") or [] if isinstance(o, dict)]
    if not outputs:
        return {}  # listed under this item's name, with no detail
    for output in outputs:
        made = str(output.get("name") or output.get("page") or "")
        if any(_same_name(name, made) for name in item.names):
            return output
    return None


_DOSES = re.compile(r"^(?P<potion>.+) \((?P<doses>[1-9]\d?)\)$")


def _decantable(item: _Item) -> list[tuple[str, int, int]]:
    """The other sizes of the same potion, as (name, its doses, this item's doses).

    Both sizes must be on the same wiki page and labelled there with the dose in their name.
    Barbarian mixes are left out: they aren't known to be decantable.
    """

    def doses(name: str) -> tuple[str, int] | None:
        match = _DOSES.match(name)
        if not match or item.variants.get(name) != f"({match['doses']})":
            return None
        return match["potion"], int(match["doses"])

    this = doses(item.name)
    if this is None or this[0].casefold().endswith(" mix"):
        return []
    others = [(name, doses(name)) for name in item.variants if name != item.name]
    return [
        (name, other[1], this[1])
        for name, other in others
        if other is not None and other[0] == this[0]
    ]


def _uses_herblore(row: sqlite3.Row, production: dict[str, Any]) -> bool:
    detailed = [skill.get("name") for skill in production.get("skills") or []]
    return "Herblore" in [*detailed, *json.loads(row["uses_skill_json"])]


def _craft_title(output: str, method: str, production: dict[str, Any]) -> str:
    skills = [s.get("name") for s in production.get("skills") or [] if s.get("name")]
    how = method or " + ".join(skills)
    return f"Make {output}" + (f" ({how})" if how else "")


def _craft_needs(
    row: sqlite3.Row, production: dict[str, Any], account: Account
) -> list[Requirement]:
    boostable = {normalise_name(s) for s in json.loads(row["is_boostable_json"])}
    membership = req.membership(_bool(row["is_members_only"]), account)
    needs = [membership] if membership else []
    detailed = production.get("skills") or []
    for entry in detailed:
        level = _int(entry.get("level"))
        name = entry.get("name", "")
        if level is None:
            needs.append(
                Requirement(kind="other", label=f"{name} level not listed", status=Status.UNKNOWN)
            )
        else:
            can_boost = bool(entry.get("boostable")) or normalise_name(name) in boostable
            needs.append(req.skill(name, level, account, boostable=can_boost))
    if not detailed:
        needs += [
            Requirement(kind="other", label=f"{name} level not listed", status=Status.UNKNOWN)
            for name in json.loads(row["uses_skill_json"])
        ]
    return needs + req.recipe_quest(production.get("quest") or "", account)


def _gather_needs(source: dict[str, Any], account: Account) -> list[Requirement]:
    membership = req.membership(source.get("is_members"), account)
    skills = [req.skill(s["name"], s["level"], account) for s in source["skills"]]
    return [membership, *skills] if membership else skills


def _craft_vs_buy(root: ItemNode) -> CraftVsBuy | None:
    buy = next((r for r in root.routes if r.method == "ge"), None)
    crafts = [r for r in root.routes if r.method == "craft"]
    if buy is None or not crafts:
        return None
    priced = [r for r in crafts if r.total_cost_gp is not None]
    missing: list[str] = [] if buy.total_cost_gp is not None else [root.item]
    if priced:
        craft_gp = min(r.total_cost_gp for r in priced if r.total_cost_gp is not None)
    else:
        craft_gp = None
        missing += [c.item for c in crafts[0].inputs if c.best_cost_gp is None]
    cheaper: Literal["buy", "craft", "equal"] | None = None
    if buy.total_cost_gp is not None and craft_gp is not None:
        difference = buy.total_cost_gp - craft_gp
        cheaper = "equal" if difference == 0 else "craft" if difference > 0 else "buy"
    return CraftVsBuy(
        buy_gp=buy.total_cost_gp, craft_gp=craft_gp, cheaper=cheaper, missing_prices=missing
    )


_ACQUISITION_BUCKETS = (
    "infobox_item",
    "recipe",
    "storeline",
    "disassembly",
    "dropsline",
    "infobox_monster",
    "item_spawns",
    "farming_crops",
    "shops",
    "locations",
    "resource_nodes",
)


def _coverage(conn: sqlite3.Connection) -> Coverage:
    found: dict[str, list[str]] = {"full": [], "partial": [], "missing": []}
    for bucket in _ACQUISITION_BUCKETS:
        state = get_state(conn, f"bucket:{bucket}") or {}
        found[state.get("coverage", "missing")].append(bucket)
    return Coverage(complete=found["full"], partial=found["partial"], missing=found["missing"])
