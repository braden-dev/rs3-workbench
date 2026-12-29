"""Item look-ups and the wishlist suggestion, for the Ask bar."""

import asyncio
import logging
import re
import sqlite3
from collections.abc import Callable
from typing import Any

from pydantic import Field

from rs3_workbench.adapters.wiki_pages import wiki_url
from rs3_workbench.core.accounts import AccountContext, OwnerType
from rs3_workbench.core.acquisition import AcquisitionResolver, AcquisitionResult, Route
from rs3_workbench.core.entities import EntityResolver
from rs3_workbench.core.nearest import RouteTravel
from rs3_workbench.db.knowledge import normalise_name
from rs3_workbench.errors import NotFoundError, ValidationFailedError, WorkbenchError
from rs3_workbench.llm.schemas import ProposalType
from rs3_workbench.llm.tool_registry import (
    MAX_ITEM_CHECKS,
    AppliedAction,
    EnoughLookedUpError,
    EvidenceCard,
    ToolArgs,
    ToolContext,
)
from rs3_workbench.llm.ui_data import ItemData, ItemRoute
from rs3_workbench.modules.items.wishlist import WishlistDraft, add_item_in, delete_item_in
from rs3_workbench.sync.incremental import WikiSync

log = logging.getLogger(__name__)

ROUTES_SHOWN = 4
# Enough for the half dozen requests of an ordinary item, at one a second. The player is waiting.
WIKI_TIMEOUT_S = 20.0
# What no page title can contain, and the backslash.
_NEVER_IN_A_NAME = frozenset("#<>[]{}|\\")


# Whose wishlists an item is on, of those that the character asking can see.
WantedBy = Callable[[AccountContext, str], set[OwnerType]]


class ItemArgs(ToolArgs):
    item: str = Field(min_length=1, max_length=120)
    quantity: int = Field(1, ge=1, le=1_000_000)


class AddWishlistPayload(ToolArgs):
    item_name: str = Field(min_length=1, max_length=120)
    quantity: int = Field(1, ge=1, le=1_000_000_000)
    note: str = Field("", max_length=500)
    owner_type: OwnerType = "account"
    # Filled in by the server while preparing; the model does not choose it.
    group_id: str | None = None


def lookup_item(
    ctx: ToolContext,
    args: ItemArgs,
    entities: EntityResolver,
    resolver: AcquisitionResolver,
    wanted_by: WantedBy,
) -> list[EvidenceCard]:
    """From the local data alone."""
    result, _ = _resolve(ctx, args, entities, resolver)
    return [item_card(result, wanted_by(ctx.account, result.root.item))]


async def find_item(
    ctx: ToolContext,
    args: ItemArgs,
    entities: EntityResolver,
    resolver: AcquisitionResolver,
    wanted_by: WantedBy,
    sync: WikiSync,
) -> list[EvidenceCard]:
    """From the local data, which is first brought up to date if it has never heard of the item.

    The wiki's answer is only ever read back out of the database, so what comes of it is subject
    to the same account policy as everything else.
    """
    result, is_known = await asyncio.to_thread(_resolve, ctx, args, entities, resolver)
    if not is_known and await _ask_wiki(ctx, args.item, sync):
        result, _ = await asyncio.to_thread(_resolve, ctx, args, entities, resolver)
    alternative = None
    if not result.root.routes and not result.root.blocked_routes:
        alternative = await asyncio.to_thread(_charged_alternative, ctx, args, entities, resolver)
    found = alternative or result
    lists = await asyncio.to_thread(wanted_by, ctx.account, found.root.item)
    card = item_card(found, lists)
    if alternative:
        card.facts.insert(
            0,
            "No direct source for the requested charge count. "
            "These sources are for a different charge count.",
        )
    return [card]


# Keep the fallback out of the acquisition tree. A fully charged necklace is useful
# advice, but its recipe, cost and transferability never apply to a partly used one.
_CHARGED = re.compile(
    r"(.+?\b(?:necklace|amulet|ring|bracelet)|(?:ring|amulet|necklace|bracelet) of .+?)"
    r"\s*\((\d{1,5})\)",
    re.I,
)


def _charged_alternative(
    ctx: ToolContext, args: ItemArgs, entities: EntityResolver, resolver: AcquisitionResolver
) -> AcquisitionResult | None:
    match = _CHARGED.fullmatch(args.item.strip())
    if not match:
        return None
    base, asked = match.groups()
    candidates = []
    for item in entities.search(base, {"item"}, limit=32):
        variant = _CHARGED.fullmatch(item.ref.name)
        if variant and variant[1].casefold() == base.casefold() and int(variant[2]) > int(asked):
            candidates.append((int(variant[2]), item.ref.name))
    for _, name in [*sorted(candidates, reverse=True)[:1], (0, base)]:
        found = resolver.resolve(ctx.account, name, args.quantity)
        if found.root.item.casefold() == name.casefold() and (
            found.root.routes or found.root.blocked_routes
        ):
            return found
    return None


def _resolve(
    ctx: ToolContext, args: ItemArgs, entities: EntityResolver, resolver: AcquisitionResolver
) -> tuple[AcquisitionResult, bool]:
    """The answer, and whether the local data knows of the item at all."""
    match = entities.resolve(args.item, {"item", "material"})
    result = resolver.resolve(ctx.account, match.ref.name if match else args.item, args.quantity)
    root = result.root
    # Something may well drop or sell an item that has no record of its own.
    return result, bool(match or root.page or root.routes or root.blocked_routes)


async def _ask_wiki(ctx: ToolContext, item: str, sync: WikiSync) -> bool:
    """Whether the local data is worth another look. Failing is no reason not to answer."""
    name = item.strip()
    # A running sync has the wiki to itself, and may be about to bring the item in anyway.
    if ctx.wiki_requests_left <= 0 or sync.is_running or not is_plain_name(name):
        return False
    if (key := normalise_name(name)) in ctx.items_looked_for:
        return False
    ctx.items_looked_for.add(key)
    ctx.item_checks_left = MAX_ITEM_CHECKS
    try:
        async with asyncio.timeout(WIKI_TIMEOUT_S):
            await sync.fetch_item(name, when_found=ctx.allow_rest_of_item, must_exist=True)
    except (NotFoundError, EnoughLookedUpError) as exc:
        log.info("Nothing about %r from the wiki: %s", name, exc)  # which is no trouble with it
    except Exception as exc:
        ctx.wiki_requests_left = 0  # don't keep the player waiting for the same thing twice
        is_expected = isinstance(exc, WorkbenchError | TimeoutError)
        reason = str(exc) or type(exc).__name__
        log.warning("Couldn't ask the wiki about %r: %s", name, reason, exc_info=not is_expected)
    finally:
        # They were for this one alone.
        ctx.item_requests_left, ctx.item_checks_left = 0, None
    # Even then: what gets in the way may be a sync that has brought the item in.
    return True


def is_plain_name(name: str) -> bool:
    """Could be what an item is called, as opposed to an address, markup or control codes."""
    return (
        any(c.isalnum() for c in name)
        and name.isprintable()
        and _NEVER_IN_A_NAME.isdisjoint(name)
        and "//" not in name
        and not name.casefold().startswith("www.")
    )


def item_card(result: AcquisitionResult, lists: set[OwnerType]) -> EvidenceCard:
    root = result.root
    facts = [_describe(route) for route in _worth_telling(root.routes)]
    facts += [_describe_blocked(route) for route in _worth_telling(root.blocked_routes)]
    facts += result.suppressed
    if (versus := result.craft_vs_buy) and versus.cheaper:
        facts.append(f"Buying costs {versus.buy_gp:,} gp, making it {versus.craft_gp:,} gp")
    if not facts:
        facts.append("No source on record. The local wiki data may not cover this item yet")
    # The dose or tier of what was found. The title backs nothing, as the model may have made it up.
    if root.page and any(c.isdigit() for c in root.item):
        facts.insert(0, f"Exact name: {root.item}")
    if "group" in lists:
        facts.append("On the group's wishlist")
    if "account" in lists:
        facts.append("On this character's own wishlist")
    quantity = f" × {root.quantity}" if root.quantity and root.quantity > 1 else ""
    return EvidenceCard(
        kind="item",
        title=f"Getting {root.item}{quantity}",
        subject=root.item,
        facts=facts,
        url=wiki_url(root.page or root.item),
        ui_data=_item_data(result, lists),
    )


def _item_data(result: AcquisitionResult, lists: set[OwnerType]) -> ItemData:
    root = result.root
    best = next(iter(root.routes), None)
    able = {
        mate.account_id: mate
        for route in root.blocked_routes
        for mate in route.teammates
        if mate.status == "met"
    }
    return ItemData(
        item=root.item,
        quantity=root.quantity,
        best_route=best
        and ItemRoute(**{name: getattr(best, name) for name in ItemRoute.model_fields}),
        teammates=list(able.values()),
        teammate_can_craft=result.teammate_can_craft,
        is_on_wishlist="account" in lists,
        is_on_group_wishlist="group" in lists,
    )


def _worth_telling(routes: list[Route]) -> list[Route]:
    """The first few, and the best of every other kind: five beaches with seaweed on them are no
    reason to leave out the shop that sells it."""
    told = routes[:ROUTES_SHOWN]
    kinds = {route.method for route in told}
    for route in routes[ROUTES_SHOWN:]:
        if route.method not in kinds:
            kinds.add(route.method)
            told.append(route)
    return told


# From what blocks a route to what may follow "needs".
_AS_A_NEED = (
    (re.compile(r"^Completed: "), ""),
    (re.compile(r"^Partial completion of (.+)$"), r"\1 (partial completion)"),
    (re.compile(r"^Started: (.+)$"), r"\1 (started)"),
    (re.compile(r"^No available way to get (.+)$"), r"\1, which this character can't get"),
    (re.compile(r"^Circular: (.+) is what is being made$"), r"\1, which is made from this"),
)


def _describe_blocked(route: Route) -> str:
    needs = []
    for reason in route.blocked_by:
        for pattern, told in _AS_A_NEED:
            reason = pattern.sub(told, reason)
        needs.append(reason)
    told = f"{route.title}: blocked — needs {'; '.join(needs)}"
    if able := [mate for mate in route.teammates if mate.status == "met"]:
        told += f"; {', '.join(m.rsn for m in able)} could {able[0].action} it"
    return told


def _nearest(travel: RouteTravel) -> str:
    parts = []
    if travel.distance_tiles and travel.direction:
        parts.append(f"walk {travel.distance_tiles} tiles {travel.direction} from there")
    if travel.status == "unknown":
        parts.append("teleport unlock unconfirmed")
    elif travel.status == "unmet":
        parts.append("this character doesn't have it")
    return f"nearest: {travel.name}{f' ({", ".join(parts)})' if parts else ''}"


def _describe(route: Route) -> str:
    nearest = _nearest(route.nearest_travel) if route.nearest_travel else None
    if route.method == "spawn":
        parts = [f"{route.title} — {', '.join(filter(None, ('free', nearest)))}"]
        nearest = None
    else:
        parts = [route.title]
    if route.price_text:
        parts.append(route.price_text)
    if route.total_cost_gp is not None:
        parts.append(f"{route.total_cost_gp:,} gp in total")
    elif route.method == "ge":
        parts.append("price unknown")
    if route.chance:
        parts.append(f"drop rate {route.chance.rarity}, not guaranteed")
    if route.inputs:
        parts.append(
            "needs " + ", ".join(f"{i.quantity or 'some'} × {i.item}" for i in route.inputs)
        )
    if open_checks := [r.label for r in route.requirements if r.status == "unknown"]:
        parts.append("unconfirmed: " + ", ".join(open_checks))
    if nearest:
        parts.append(nearest)
    if route.risk.warn or (route.method == "spawn" and route.risk.level == "dangerous"):
        parts.append(f"risk {route.risk.level.replace('_', ' ')}")
    return "; ".join(parts)


class AddWishlistProposal:
    proposal_type: ProposalType = "add_wishlist_item"
    description = "Add an item to the personal ('account') or shared ('group') wishlist."
    payload = AddWishlistPayload

    def __init__(self, entities: EntityResolver) -> None:
        self._entities = entities

    def prepare(self, ctx: ToolContext, payload: AddWishlistPayload) -> tuple[str, None]:
        group = ctx.account.group if payload.owner_type == "group" else None
        if payload.owner_type == "group" and group is None:
            raise ValidationFailedError(f"{ctx.account.account.rsn} is not in a group")
        # The player approves this for the group they are in now, not whichever is next.
        payload.group_id = group.id if group else None
        if match := self._entities.resolve(payload.item_name, {"item", "material"}):
            payload.item_name = match.ref.name
        where = f"group wishlist ({group.name})" if group else "wishlist"
        return f"Add {payload.quantity:,} × {payload.item_name} to the {where}", None

    def apply(
        self,
        conn: sqlite3.Connection,
        account: AccountContext,
        payload: AddWishlistPayload,
        expected_version: int | None,
        now: str,
    ) -> AppliedAction:
        item = add_item_in(conn, account, WishlistDraft(**payload.model_dump()), now)
        return AppliedAction(
            message=f"Added {item.item_name}",
            wishlist_item_id=item.id,
            undo={"item_id": item.id},
            post_apply_version=item.version,
        )

    def undo(
        self,
        conn: sqlite3.Connection,
        account: AccountContext,
        undo: dict[str, Any],
        post_apply_version: int,
        now: str,
    ) -> AppliedAction:
        # Undo must not delete something that has been edited or claimed since.
        delete_item_in(conn, account, undo["item_id"], post_apply_version)
        return AppliedAction(message="Removed from the wishlist")
