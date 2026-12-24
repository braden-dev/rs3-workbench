"""The Voice of Seren, cached so that every open client doesn't ask the feed itself."""

import logging
from datetime import datetime, timedelta

from rs3_workbench.adapters.weird_gloop import VoiceOfSeren, WeirdGloopClient
from rs3_workbench.clock import Clock, utcnow
from rs3_workbench.db.connection import Database
from rs3_workbench.db.knowledge import cache_get, cache_put
from rs3_workbench.errors import UpstreamError

log = logging.getLogger(__name__)

NAMESPACE = "vos"
KEY = "current"
RETRY_SECONDS = 60


class VoiceOfSerenService:
    def __init__(
        self, knowledge: Database, client: WeirdGloopClient, clock: Clock = utcnow
    ) -> None:
        self._db = knowledge
        self._client = client
        self._clock = clock
        self._retry_at: datetime | None = None

    def current(self, now: datetime) -> VoiceOfSeren | None:
        """This hour's districts, or None if they aren't known: last hour's are just wrong."""
        with self._db.read() as conn:
            entry = cache_get(conn, NAMESPACE, KEY)
        voice = VoiceOfSeren.model_validate(entry.payload) if entry else None
        return voice if voice and voice.is_current(now) else None

    async def refresh_if_stale(self) -> None:
        now = self._clock()
        if self.current(now) or (self._retry_at and now < self._retry_at):
            return
        # Also limits re-asking while the feed itself lags behind the hour.
        self._retry_at = now + timedelta(seconds=RETRY_SECONDS)
        try:
            voice = await self._client.fetch_vos()
        except UpstreamError as exc:
            log.warning("Voice of Seren is unavailable: %s", exc.message)
            return
        with self._db.write() as conn:
            cache_put(
                conn,
                NAMESPACE,
                [(KEY, voice.model_dump(mode="json"))],
                fetched_at=now,
                ttl_seconds=3600,
            )
