"""Pages read from the wiki when somebody asks for them, and kept for the next one who does.

Reading takes a moment, and in it another read or a sync can get in between. Nothing older than
what is there ever replaces it, whichever finishes first.
"""

import asyncio
import itertools
import sqlite3
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Protocol

from rs3_workbench.clock import Clock
from rs3_workbench.db.connection import Database
from rs3_workbench.db.saved import Page, Saved
from rs3_workbench.errors import InvalidStateError, UpstreamError

# How many times by then a sync had begun or ended, and how many times one had let go of pages.
type Moment = tuple[int, int]


class Shelf[P: Page](Protocol):
    """Where they are kept: ``db/articles.py`` and ``db/places.py``."""

    def load(self, conn: sqlite3.Connection, title: str) -> Saved[P] | None: ...

    def load_later_revision(self, conn: sqlite3.Connection, page: P) -> Saved[P] | None: ...

    def save(
        self, conn: sqlite3.Connection, page: P, *, asked_for: str, fetched_at: datetime
    ) -> None: ...


@dataclass(eq=False)
class Read[P: Page]:
    """A page on its way from the wiki, and what other reads have saved in the meantime.

    Requests to the wiki go out one after another, but what comes of them can be ready in any
    order. All that is kept here is written and read under the write lock.
    """

    asked_for: str
    number: int
    # The numbers of the others, with the titles they saved something for.
    saved_meanwhile: list[tuple[int, set[str], Saved[P]]] = field(default_factory=list)
    is_over: bool = False

    def is_outdated(self, page: P) -> bool:
        """Whether something newer has been saved for a title that this is about to be saved for.
        Either can be the name of the page or one that leads to it, now or until a moment ago."""
        titles = {page.page, self.asked_for}
        return any(
            not titles.isdisjoint(others) and self._is_newer(number, other.page, page)
            for number, others, other in self.saved_meanwhile
        )

    def newer_copy(self, page: P) -> Saved[P] | None:
        """The last one saved meanwhile that is of the same page."""
        for number, _, other in reversed(self.saved_meanwhile):
            if _is_same_page(other.page, page) and self._is_newer(number, other.page, page):
                return other
        return None

    def _is_newer(self, number: int, other: P, page: P) -> bool:
        if _is_same_page(other, page) and other.revid and page.revid and other.revid != page.revid:
            return other.revid > page.revid
        # Revisions of different pages say nothing about where a title leads. And one revision
        # can look different after a change to a template.
        return number > self.number


def _is_same_page(one: Page, other: Page) -> bool:
    return one.page == other.page and one.page_id == other.page_id


class PageCache[P: Page]:
    def __init__(
        self,
        shelf: Shelf[P],
        fetch: Callable[[str], Awaitable[P]],
        *,
        max_age: timedelta,
        db: Database,
        moment: Callable[[], Moment],
        keeping: Callable[[Moment], AbstractContextManager[sqlite3.Connection]],
        clock: Clock,
    ) -> None:
        """``moment`` and ``keeping`` are how ``WikiSync`` keeps out what was asked for before a
        sync began, or before it let go of what had changed."""
        self._shelf = shelf
        self._fetch = fetch
        self._max_age = max_age
        self._db = db
        self._moment = moment
        self._keeping = keeping
        self._clock = clock
        self.reads: list[Read[P]] = []  # those under way
        self._numbers = itertools.count()

    async def read(self, title: str) -> tuple[Saved[P], bool]:
        """A page, and whether it was here already. That is so if it was fetched lately enough.

        Old is better than nothing: if the wiki can't be reached, or has been asked enough,
        any saved copy will do.
        """
        saved = await asyncio.to_thread(self.load, title)
        if saved and self._clock() - saved.fetched_at < self._max_age:
            return saved, True
        moment = self._moment()
        read = Read[P](title, next(self._numbers))
        self.reads.append(read)
        try:
            page = await self._fetch(title)
            fetched = Saved(page, self._clock())
            try:
                newest = await asyncio.to_thread(self.keep, read, fetched, moment)
            except InvalidStateError:
                # A sync that began, published or ended meanwhile may have used up the news of a
                # change to it. It can still be read, but not kept.
                newest = await asyncio.to_thread(self._later_revision, page) or fetched
        except UpstreamError:
            if saved:
                return saved, True
            raise
        finally:
            read.is_over = True
            self.reads.remove(read)
        return newest, newest is not fetched

    def keep(self, read: Read[P], fetched: Saved[P], moment: Moment) -> Saved[P]:
        """Saves it unless something newer has been saved, and returns the newest there is."""
        page = fetched.page
        with self._keeping(moment) as conn:
            # The wiki's servers aren't all equally up to date. One that is behind can answer long
            # after a later revision was saved, so also before this read began. Where it says that
            # the title leads isn't kept either: that can be just as old.
            if later := self._shelf.load_later_revision(conn, page):
                return later
            # If its task was cancelled, nobody has told it of what was saved since then.
            if read.is_over or read.is_outdated(page):
                return read.newer_copy(page) or fetched
            self._shelf.save(conn, page, asked_for=read.asked_for, fetched_at=fetched.fetched_at)
            for other in list(self.reads):
                if other is not read:
                    titles = {page.page, read.asked_for}
                    other.saved_meanwhile.append((read.number, titles, fetched))
            return fetched

    def _later_revision(self, page: P) -> Saved[P] | None:
        with self._db.read() as conn:
            return self._shelf.load_later_revision(conn, page)

    def load(self, title: str) -> Saved[P] | None:
        with self._db.read() as conn:
            return self._shelf.load(conn, title)
