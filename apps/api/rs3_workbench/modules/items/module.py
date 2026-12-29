"""Item resolver and wishlists."""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Query, Response

from rs3_workbench.api.deps import AccountDep
from rs3_workbench.core.acquisition import AcquisitionResolver, AcquisitionResult
from rs3_workbench.core.entities import EntityMatch, EntityResolver
from rs3_workbench.core.policy import GePolicy
from rs3_workbench.core.prices import PriceService
from rs3_workbench.llm.tool_registry import EvidenceCard, Tool, ToolContext, ToolRegistry
from rs3_workbench.modules.base import PulseCard, RequestContext
from rs3_workbench.modules.items.tools import (
    AddWishlistProposal,
    ItemArgs,
    find_item,
    lookup_item,
)
from rs3_workbench.modules.items.wishlist import (
    WishlistChanges,
    WishlistDraft,
    WishlistItem,
    WishlistStore,
)
from rs3_workbench.sync.incremental import WikiSync


class ItemsModule:
    module_id = "items"
    display_name = "Items"
    description = "How this character can get an item, and what they or their group still need."

    def __init__(
        self,
        entities: EntityResolver,
        acquisition: AcquisitionResolver,
        prices: PriceService,
        wishlist: WishlistStore,
        sync: WikiSync,
    ) -> None:
        self._entities = entities
        self._acquisition = acquisition
        self._prices = prices
        self._wishlist = wishlist
        self._sync = sync

    def register_routes(self, router: APIRouter) -> None:
        @router.get("/items/search")
        def search(q: Annotated[str, Query(max_length=100)]) -> list[EntityMatch]:
            return self._entities.search(q, {"item", "material"})

        @router.get("/items/acquisition")
        async def acquisition(
            ctx: AccountDep,
            item: Annotated[str, Query(min_length=1, max_length=120)],
            quantity: Annotated[int, Query(ge=1, le=1_000_000_000)] = 1,
            ancestors: Annotated[list[str] | None, Query(max_length=50)] = None,
        ) -> AcquisitionResult:
            if ctx.policy.ge_policy is GePolicy.FULL:
                await self._prices.refresh_if_stale()
            return await asyncio.to_thread(
                self._acquisition.resolve, ctx, item, quantity, ancestors=ancestors or ()
            )

        @router.post("/items/fetch")
        async def fetch_from_wiki(
            item: Annotated[str, Query(min_length=1, max_length=120)],
        ) -> dict[str, int]:
            """Pull one item's data from the wiki, if the catalogues here may lack it."""
            return await self._sync.fetch_item(item)

        @router.get("/wishlist")
        def list_wishlist(ctx: AccountDep) -> list[WishlistItem]:
            return self._wishlist.list_items(ctx)

        @router.post("/wishlist", status_code=201)
        def add_to_wishlist(ctx: AccountDep, draft: WishlistDraft) -> WishlistItem:
            return self._wishlist.add(ctx, draft)

        @router.patch("/wishlist/{item_id}")
        def update_wishlist_item(
            ctx: AccountDep, item_id: str, changes: WishlistChanges, expected_version: int
        ) -> WishlistItem:
            return self._wishlist.update(ctx, item_id, changes, expected_version)

        @router.delete("/wishlist/{item_id}", status_code=204)
        def delete_wishlist_item(ctx: AccountDep, item_id: str, expected_version: int) -> Response:
            self._wishlist.delete(ctx, item_id, expected_version)
            return Response(status_code=204)

        @router.post("/wishlist/{item_id}/claim")
        def claim(ctx: AccountDep, item_id: str) -> WishlistItem:
            return self._wishlist.claim(ctx, item_id)

        @router.post("/wishlist/{item_id}/release")
        def release(ctx: AccountDep, item_id: str) -> WishlistItem:
            return self._wishlist.release(ctx, item_id)

    def register_tools(self, registry: ToolRegistry) -> None:
        registry.add_tool(
            Tool(
                "get_item_sources",
                "How this character can obtain an item: shops, crafting, drops, prices, and "
                "which requirements they meet. Also asks the wiki about items that aren't in the "
                "local data yet.",
                ItemArgs,
                lambda ctx, args: find_item(
                    ctx,
                    args,
                    self._entities,
                    self._acquisition,
                    self._wishlist.wanted_by,
                    self._sync,
                ),
                progress="Finding sources of {item}",
            )
        )
        registry.add_proposal(AddWishlistProposal(self._entities))

    def lookup_item(self, ctx: ToolContext, args: ItemArgs) -> list[EvidenceCard]:
        """Saved data only."""
        return lookup_item(ctx, args, self._entities, self._acquisition, self._wishlist.wanted_by)

    async def refresh(self) -> None:
        return None

    def get_pulse_cards(self, ctx: RequestContext) -> list[PulseCard]:
        return []
