"""What the web client needs to draw an evidence card as more than a list of facts.

Only for the player's screen. The model isn't shown any of it: what it may repeat has to be among
the card's facts, which is also where its figures are checked.
"""

from typing import Annotated, Literal

from pydantic import Field

from rs3_workbench.core.acquisition import Method, TeammateCapability
from rs3_workbench.core.nearest import RouteTravel
from rs3_workbench.core.places import MapSpot
from rs3_workbench.core.requirements import Status
from rs3_workbench.core.travel import TravelOption
from rs3_workbench.core.view import View


class PlaceData(View):
    kind: Literal["place"] = "place"
    title: str
    page: str
    url: str
    summary: str = ""
    location_text: str = ""
    # On the wiki's own servers, both of them.
    image_url: str | None = None
    image_large_url: str | None = None
    image_alt: str = ""
    map_version: str
    # None if the wiki has no map of it.
    spot: MapSpot | None = None
    # The best way there for this character, if any is known.
    travel: TravelOption | None = None


class ItemRoute(View):
    method: Method
    title: str
    status: Status
    price_text: str | None = None
    total_cost_gp: int | None = None
    locations: list[str] = Field(default_factory=list)
    spawn_count: int | None = None
    nearest_travel: RouteTravel | None = None


class ItemData(View):
    kind: Literal["item"] = "item"
    item: str
    quantity: int | None = None
    # None if this character has no way to get it that is on record.
    best_route: ItemRoute | None = None
    # Who else in the group could make it. That they will is another matter.
    teammates: list[TeammateCapability] = Field(default_factory=list)
    teammate_can_craft: bool = False
    # Open entries only, as they were when this was looked up.
    is_on_wishlist: bool = False
    is_on_group_wishlist: bool = False


class WikiData(View):
    kind: Literal["wiki"] = "wiki"
    title: str
    page: str
    url: str
    summary: str
    sections: list[str] = Field(default_factory=list)


UiData = Annotated[PlaceData | ItemData | WikiData, Field(discriminator="kind")]
