"""Item look-ups and the wishlist suggestion, for the Ask bar."""

import sqlite3
from typing import Any

from pydantic import Field

from rs3_workbench.adapters.wiki_pages import wiki_url
from rs3_workbench.core.accounts import AccountContext, OwnerType
from rs3_workbench.core.acquisition import AcquisitionResolver, AcquisitionResult, Route
from rs3_workbench.core.entities import EntityResolver
from rs3_workbench.errors import ValidationFailedError
from rs3_workbench.llm.schemas import ProposalType
from rs3_workbench.llm.tool_registry import AppliedAction, EvidenceCard, ToolArgs, ToolContext
from rs3_workbench.modules.items.wishlist import WishlistDraft, add_item_in, delete_item_in

ROUTES_SHOWN = 4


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
    ctx: ToolContext, args: ItemArgs, entities: EntityResolver, resolver: AcquisitionResolver
) -> list[EvidenceCard]:
    match = entities.resolve(args.item, {"item", "material"})
    name = match.ref.name if match else args.item
    return [item_card(resolver.resolve(ctx.account, name, args.quantity))]


def item_card(result: AcquisitionResult) -> EvidenceCard:
    root = result.root
    facts = [_describe(route) for route in root.routes[:ROUTES_SHOWN]]
    facts += [
        f"Not possible for this account: {route.title} ({'; '.join(route.blocked_by)})"
        for route in root.blocked_routes[:ROUTES_SHOWN]
    ]
    facts += result.suppressed
    if (versus := result.craft_vs_buy) and versus.cheaper:
        facts.append(f"Buying costs {versus.buy_gp:,} gp, making it {versus.craft_gp:,} gp")
    if not facts:
        facts.append("No source on record. The local wiki data may not cover this item yet")
    quantity = f" × {root.quantity}" if root.quantity and root.quantity > 1 else ""
    return EvidenceCard(
        kind="item",
        title=f"Getting {root.item}{quantity}",
        subject=root.item,
        facts=facts,
        url=wiki_url(root.page or root.item),
    )


def _describe(route: Route) -> str:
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
    if route.risk.warn:
        parts.append(f"risk {route.risk.level.replace('_', ' ')}")
    if able := [mate.rsn for mate in route.teammates if mate.status == "met"]:
        parts.append(f"{', '.join(able)} could make it")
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
