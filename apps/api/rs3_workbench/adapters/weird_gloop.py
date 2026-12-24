"""Weird Gloop services: the Voice of Seren and real-time Grand Exchange prices."""

from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ValidationError

from rs3_workbench.adapters.wiki_http import PoliteClient
from rs3_workbench.clock import parse_iso
from rs3_workbench.errors import UpstreamError

VOS_URL = "https://api.weirdgloop.org/runescape/vos"
PRICES_URL = "https://prices.runescape.wiki/api/v2/rs"


class VoiceOfSeren(BaseModel):
    districts: list[str]
    reported_at: datetime

    def is_current(self, now: datetime) -> bool:
        """The Voice moves on the hour, and the crowd-sourced feed can lag behind it."""
        hour = now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
        return self.reported_at >= hour


class PriceQuote(BaseModel):
    """Latest trades. A side nobody has traded is ``None``: unknown, never free."""

    high: int | None = None
    high_time: int | None = None
    low: int | None = None
    low_time: int | None = None


class PriceMapping(BaseModel):
    item_id: int
    name: str
    limit: int | None = None


def parse_vos(payload: Any) -> VoiceOfSeren:
    try:
        return VoiceOfSeren(
            districts=[payload["district1"], payload["district2"]],
            reported_at=parse_iso(payload["timestamp"]),
        )
    except (KeyError, TypeError, ValueError, ValidationError) as exc:
        raise UpstreamError("Voice of Seren feed had an unexpected shape") from exc


def parse_latest_prices(payload: Any) -> dict[int, PriceQuote]:
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise UpstreamError("Price feed had an unexpected shape")
    return {
        int(item_id): PriceQuote(
            high=quote.get("high"),
            high_time=quote.get("highTime"),
            low=quote.get("low"),
            low_time=quote.get("lowTime"),
        )
        for item_id, quote in data.items()
    }


def parse_price_mapping(payload: Any) -> list[PriceMapping]:
    if not isinstance(payload, list):
        raise UpstreamError("Price mapping had an unexpected shape")
    return [
        PriceMapping(item_id=row["id"], name=row["name"], limit=row.get("limit"))
        for row in payload
        if isinstance(row, dict) and "id" in row and "name" in row
    ]


class WeirdGloopClient:
    def __init__(self, client: PoliteClient) -> None:
        self._client = client

    async def fetch_vos(self) -> VoiceOfSeren:
        return parse_vos(await self._client.get_json(VOS_URL))

    async def fetch_latest_prices(self) -> dict[int, PriceQuote]:
        return parse_latest_prices(await self._client.get_json(f"{PRICES_URL}/latest"))

    async def fetch_price_mapping(self) -> list[PriceMapping]:
        return parse_price_mapping(await self._client.get_json(f"{PRICES_URL}/mapping"))
