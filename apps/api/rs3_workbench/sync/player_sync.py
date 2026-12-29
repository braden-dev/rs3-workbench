"""Server-side player polling. Manual syncs share the same lock and paced Jagex client."""

import asyncio
import logging
from datetime import timedelta

from rs3_workbench.adapters.jagex_platform import JagexPlatformClient
from rs3_workbench.clock import Clock, parse_iso
from rs3_workbench.core.accounts import Account, AccountStore

log = logging.getLogger(__name__)


class PlayerSync:
    def __init__(
        self, accounts: AccountStore, jagex: JagexPlatformClient, clock: Clock, minutes: int
    ) -> None:
        self.accounts = accounts
        self.jagex = jagex
        self.clock = clock
        self.interval = timedelta(minutes=minutes)
        self._lock = asyncio.Lock()

    @property
    def is_enabled(self) -> bool:
        return bool(self.interval)

    async def refresh(self, account: Account, *, background: bool = False) -> Account:
        async with self._lock:
            if background:
                # A manual refresh may have finished while we waited for another character.
                account = self.accounts.context(account.id).account
                if (
                    account.synced_at
                    and parse_iso(account.synced_at) + self.interval > self.clock()
                ):
                    return account
            data = await self.jagex.fetch_player(account.rsn)
            return self.accounts.store_sync(account.id, data, self.clock())

    async def check(self) -> None:
        if not self.is_enabled:
            return
        for account in self.accounts.all():
            try:
                await self.refresh(account, background=True)
            except Exception:
                # A private profile or a deleted account must not stop other players' syncs.
                log.warning("Could not refresh a character. Will retry next player sync.")

    async def run(self) -> None:
        while self.is_enabled:
            try:
                await self.check()
            except Exception:
                log.exception("Could not check the list of characters")
            await asyncio.sleep(self.interval.total_seconds())
