"""Checking the wiki for changes unasked, every ``RS3WB_AUTO_SYNC_HOURS``.

When the next check is due follows from what ``knowledge.db`` says about the last sync, not
from how long this process has been up. So restarting doesn't cause one, a sync somebody ran by
hand puts it off, and a computer that was asleep catches up when it wakes.

It only ever keeps data fresh. The first download is an administrator's decision, and until
there has been one (no watermark) nothing is sent to the wiki.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta

from rs3_workbench.clock import Clock, iso, parse_iso, utcnow
from rs3_workbench.sync.incremental import SyncReport, SyncStatus, Watermark, WikiSync

log = logging.getLogger(__name__)

# How often to look at whether a check is due. Costs one small local read.
POLL_S = 60.0
# After a failure. The wiki may be back long before the next regular check.
RETRY_AFTER = timedelta(hours=1)


class AutoSync:
    def __init__(
        self,
        sync: WikiSync,
        every_hours: float,
        clock: Clock = utcnow,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.every_hours = every_hours
        self._sync = sync
        self._interval = timedelta(hours=every_hours)
        self._clock = clock
        self._sleep = sleep
        # Set by a crash, which unlike a failed sync leaves no report to count from.
        self._not_before: datetime | None = None

    @property
    def is_enabled(self) -> bool:
        return self.every_hours > 0

    async def run(self) -> None:
        """Until cancelled."""
        while self.is_enabled:
            await self.check()
            await self._sleep(POLL_S)

    async def check(self) -> None:
        """Sync if it is time to. Never raises: there is nobody to raise it to."""
        try:
            due = self.next_at()
            # Nothing awaits between this look and the sync reserving its slot.
            if due is None or due > self._clock() or self._sync.is_running:
                return
            report = await self._sync.run_incremental()
        except Exception:
            log.exception("The automatic wiki check crashed")
            self._not_before = self._clock() + self._retry_after
            return
        if report.status == "ok":  # the sync itself logs a failure
            log.info("Checked the wiki for changes: %d since last time", report.changes_seen)

    def next_at(self) -> datetime | None:
        """When the next check is due, which may be in the past. None if there won't be one."""
        return self._due(*self._sync.history())

    def status(self) -> SyncStatus:
        status = self._sync.status()
        due = self._due(status.watermark, status.last_sync)
        return status.model_copy(
            update={
                "auto_sync_hours": self.every_hours,
                "next_auto_sync_at": iso(due) if due else None,
            }
        )

    def _due(self, watermark: Watermark | None, last: SyncReport | None) -> datetime | None:
        if not self.is_enabled or watermark is None:
            return None
        due = self._clock()
        if last is not None:
            wait = self._interval if last.status == "ok" else self._retry_after
            due = parse_iso(last.finished_at) + wait
        return max(due, self._not_before) if self._not_before else due

    @property
    def _retry_after(self) -> timedelta:
        return min(self._interval, RETRY_AFTER)
