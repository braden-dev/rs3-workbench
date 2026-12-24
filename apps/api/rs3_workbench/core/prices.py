"""Grand Exchange price lookups over the live cache. Missing sides stay ``None``."""

import logging
import sqlite3
from datetime import UTC, datetime

from pydantic import BaseModel

from rs3_workbench.adapters.weird_gloop import PriceQuote, WeirdGloopClient
from rs3_workbench.clock import Clock, iso, utcnow
from rs3_workbench.db.connection import Database
from rs3_workbench.db.knowledge import cache_get, cache_put
from rs3_workbench.errors import UpstreamError

log = logging.getLogger(__name__)

NAMESPACE = "ge_price"
_MARKER = "fetched"
TTL_SECONDS = 300


class ItemPrice(BaseModel):
    """What an instant buy costs and an instant sale returns, with each trade's own time."""

    instant_buy: int | None
    instant_buy_at: str | None
    instant_sell: int | None
    instant_sell_at: str | None
    is_stale: bool


def _when(epoch: int | None) -> str | None:
    return iso(datetime.fromtimestamp(epoch, UTC)) if epoch else None


def lookup_price(conn: sqlite3.Connection, item_id: int, now: datetime) -> ItemPrice | None:
    entry = cache_get(conn, NAMESPACE, str(item_id))
    if entry is None:
        return None
    quote = PriceQuote.model_validate(entry.payload)
    return ItemPrice(
        instant_buy=quote.high,
        instant_buy_at=_when(quote.high_time),
        instant_sell=quote.low,
        instant_sell_at=_when(quote.low_time),
        is_stale=not entry.is_fresh(now),
    )


def store_prices(
    conn: sqlite3.Connection, quotes: dict[int, PriceQuote], fetched_at: datetime
) -> None:
    conn.execute("DELETE FROM live_cache WHERE namespace = ?", (NAMESPACE,))
    entries = [(str(item_id), quote.model_dump()) for item_id, quote in quotes.items()]
    cache_put(
        conn,
        NAMESPACE,
        [*entries, (_MARKER, {"count": len(entries)})],
        fetched_at=fetched_at,
        ttl_seconds=TTL_SECONDS,
    )


class PriceService:
    def __init__(
        self, knowledge: Database, client: WeirdGloopClient, clock: Clock = utcnow
    ) -> None:
        self._db = knowledge
        self._client = client
        self._clock = clock
        self._retry_after: datetime | None = None

    async def refresh_if_stale(self) -> None:
        """Best effort. On failure the last known prices stay, marked stale."""
        now = self._clock()
        with self._db.read() as conn:
            marker = cache_get(conn, NAMESPACE, _MARKER)
        if marker and marker.is_fresh(now):
            return
        if self._retry_after and now < self._retry_after:
            return
        try:
            quotes = await self._client.fetch_latest_prices()
        except UpstreamError as exc:
            log.warning("Keeping last known prices: %s", exc.message)
            self._retry_after = datetime.fromtimestamp(now.timestamp() + 60, UTC)
            return
        with self._db.write() as conn:
            store_prices(conn, quotes, self._clock())
