"""Keeping ``knowledge.db`` fresh without re-downloading the wiki.

``recentchanges`` says which pages *may* matter; revision ids and content hashes say whether
they really changed. A page that was moved is found again by its id, and only an explicit
"missing" from the wiki counts as a deletion: an answer with gaps in it is a failed sync.

Each sync does all of its network work first and then publishes in one ``knowledge.db``
transaction together with the watermark, so a failure at any point leaves the previous data
intact and the same window is replayed next time.

Only one sync runs at a time, and nothing that was read before a sync began is published after
it: the sync may have brought something newer, and used up the change that said so.
"""

import asyncio
import contextlib
import itertools
import logging
import sqlite3
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field

from rs3_workbench.adapters.quest_order import (
    OPTIMAL_ORDER_PAGE,
    ORDER_PARSER_VERSION,
    QuestOrder,
    parse_quest_order,
)
from rs3_workbench.adapters.wiki_bucket import BUCKETS, BucketClient, Row
from rs3_workbench.adapters.wiki_html import wiki_url
from rs3_workbench.adapters.wiki_http import PoliteClient
from rs3_workbench.adapters.wiki_pages import (
    PARSER_VERSION,
    QUICK_GUIDE_SUFFIX,
    QuickGuide,
    RenderedPage,
    WikiPage,
    WikiPages,
    WikiSection,
    page_from_source,
    parse_quick_guide,
)
from rs3_workbench.clock import Clock, iso, parse_iso, utcnow
from rs3_workbench.core.view import View
from rs3_workbench.db.articles import (
    SavedArticle,
    delete_all_articles,
    delete_articles,
    load_article,
    load_later_revision,
    save_article,
)
from rs3_workbench.db.connection import Database
from rs3_workbench.db.guides import (
    delete_guide,
    delete_page,
    may_replace,
    note_titles,
    removed_title,
    save_guide,
    save_page,
)
from rs3_workbench.db.knowledge import (
    BUCKET_TABLES,
    add_alias,
    get_state,
    is_removed_quest,
    replace_bucket,
    replace_bucket_scope,
    set_state,
)
from rs3_workbench.db.quest_order import (
    load_quest_order,
    quest_order_state,
    save_quest_order,
)
from rs3_workbench.errors import InvalidStateError, NotFoundError, UpstreamError, WorkbenchError
from rs3_workbench.sync.seed import golden_quest_order

log = logging.getLogger(__name__)

OVERLAP = timedelta(minutes=10)
# MediaWiki prunes recentchanges after about this long, so an older watermark proves nothing.
RETENTION = timedelta(days=30)
# Template and Lua edits don't bump a page's revision; re-reading old guides catches those.
HOT_GUIDE_MAX_AGE = timedelta(days=7)
# Articles have prices in them, and not everybody has the wiki checked for changes.
ARTICLE_MAX_AGE = timedelta(hours=24)

WATERMARK = "rc_watermark"
STATUS = "last_sync"
QUESTS = "infobox_quest"
# Of the quests known to be in the order, how many a new one must have. Quests get added to it
# but hardly ever taken off, so when many are gone, the page is broken or laid out differently.
MIN_ORDER_SHARE = 0.9


class Watermark(BaseModel):
    last_rc_timestamp: str
    last_rc_id: int = 0


class SyncReport(View):
    status: Literal["ok", "failed"]
    mode: Literal["initialised", "incremental", "full_verification"] | None = None
    changes_seen: int = 0
    guides_refreshed: list[str] = Field(default_factory=list)
    pages_refreshed: list[str] = Field(default_factory=list)
    bucket_rows: dict[str, int] = Field(default_factory=dict)
    removed: list[str] = Field(default_factory=list)
    needs_full_bucket_sync: bool = False
    warnings: list[str] = Field(default_factory=list)
    error: str | None = None
    finished_at: str = ""


class BucketStatus(View):
    coverage: Literal["missing", "partial", "full"] = "missing"
    origin: str | None = None
    synced_at: str | None = None
    # Edits may have been missed since; only a new full sync can tell.
    is_stale: bool = False
    rows: int


class SyncStatus(View):
    running: bool
    watermark: Watermark | None
    last_sync: SyncReport | None
    # Both filled in by ``sync/scheduler.py``. 0 when nothing is checked unasked.
    auto_sync_hours: float = 0
    # None also while there is nothing to keep fresh yet.
    next_auto_sync_at: str | None = None
    buckets: dict[str, BucketStatus]
    guides: int
    pages: int
    teleports: int


class WikiArticle(View):
    title: str
    page: str
    revid: int | None = None
    url: str
    sections: list[WikiSection] = Field(default_factory=list)
    # From ``adapters/wiki_html.py``, and so safe to put on a page as it is.
    html: str
    fetched_at: str
    from_cache: bool


@dataclass(eq=False)
class _Read:
    """An article on its way from the wiki, and what other reads have saved in the meantime.

    Requests to the wiki go out one after another, but what comes of them can be ready in any
    order. All that is kept here is written and read under the write lock.
    """

    asked_for: str
    number: int
    # The numbers of the others, with the titles they saved something for.
    saved_meanwhile: list[tuple[int, set[str], SavedArticle]] = field(default_factory=list)
    is_over: bool = False

    def is_outdated(self, page: RenderedPage) -> bool:
        """Whether something newer has been saved for a title that this is about to be saved for.
        Either can be the name of the page or one that leads to it, now or until a moment ago."""
        titles = {page.page, self.asked_for}
        return any(
            not titles.isdisjoint(others) and self._is_newer(number, other.page, page)
            for number, others, other in self.saved_meanwhile
        )

    def newer_copy(self, page: RenderedPage) -> SavedArticle | None:
        """The last one saved meanwhile that is of the same page."""
        for number, _, other in reversed(self.saved_meanwhile):
            if _is_same_page(other.page, page) and self._is_newer(number, other.page, page):
                return other
        return None

    def _is_newer(self, number: int, other: RenderedPage, page: RenderedPage) -> bool:
        if _is_same_page(other, page) and other.revid and page.revid and other.revid != page.revid:
            return other.revid > page.revid
        # Revisions of different pages say nothing about where a title leads. And one revision
        # can look different after a change to a template.
        return number > self.number


def _is_same_page(one: RenderedPage, other: RenderedPage) -> bool:
    return one.page == other.page and one.page_id == other.page_id


@dataclass
class _Tracked:
    """What is held locally, i.e. what a wiki change could possibly affect."""

    # Quest -> every title that its guide depends on: those it is asked for by, which can have led
    # elsewhere or nowhere, and those that they led to.
    guides: dict[str, set[str]]
    pages: set[str]
    revids: dict[str, int | None]
    # Title -> page id, where known.
    page_ids: dict[str, int]
    stale_guides: set[str]
    bucket_pages: dict[str, set[str]]
    full_buckets: set[str]
    # The page that the quest order is read from, and whether to read it whatever has changed.
    order_page: str
    is_order_due: bool


@dataclass(frozen=True)
class _Move:
    page_id: int | None
    target: str


@dataclass
class _Changes:
    rcids: dict[int, str] = field(default_factory=dict)
    touched: set[str] = field(default_factory=set)
    # As well as those, what isn't an article, such as "Update:" and "File:" pages.
    all_titles: set[str] = field(default_factory=set)
    moved: dict[str, _Move] = field(default_factory=dict)
    newest: tuple[str, int] | None = None


@dataclass
class _Plan:
    # By the quest that each was held for. What becomes of them is decided when they are published.
    guides: dict[str, QuickGuide] = field(default_factory=dict)
    pages: list[WikiPage] = field(default_factory=list)
    order: QuestOrder | None = None
    removed_guides: set[str] = field(default_factory=set)
    removed_pages: set[str] = field(default_factory=set)
    bucket_rows: dict[str, tuple[set[str], list[Row]]] = field(default_factory=dict)
    # Old title -> where that page is now.
    renamed: dict[str, str] = field(default_factory=dict)


class WikiSync:
    def __init__(
        self,
        knowledge: Database,
        client: PoliteClient,
        buckets: BucketClient,
        pages: WikiPages,
        clock: Clock = utcnow,
    ) -> None:
        self._db = knowledge
        self._client = client
        self._buckets = buckets
        self._pages = pages
        self._clock = clock
        # Goes up when a sync begins and when it ends. Whoever remembers the number can tell
        # whether either has happened since.
        self._generation = 0
        self._is_reserved = False
        self._reads: list[_Read] = []  # those under way
        self._read_numbers = itertools.count()

    @property
    def is_running(self) -> bool:
        return self._is_reserved

    def reserve(self) -> int:
        """Become the one sync that may run, or raise. Awaits nothing, so whoever gets this can
        promise a sync. What is returned must be handed back to ``release``."""
        self._refuse_if_running()
        self._generation += 1
        self._is_reserved = True
        return self._generation

    def release(self, slot: int) -> None:
        """May be repeated: it never ends a later sync's turn."""
        if slot == self._generation:
            self._generation += 1  # a cancelled sync may have left a thread about to publish
            self._is_reserved = False

    @contextlib.contextmanager
    def _publishing(self, generation: int) -> Iterator[sqlite3.Connection]:
        """A write transaction, unless a sync has begun or ended since ``generation``.

        Checked under the write lock because it can take a while to get that, and a thread that
        is waiting for it carries on when the task that sent it is cancelled.
        """
        with self._db.write() as conn:
            if generation != self._generation:
                raise InvalidStateError("The wiki data was being updated meanwhile. Try again")
            yield conn

    # ------------------------------------------------------------------ incremental

    async def run_incremental(self) -> SyncReport:
        slot = self.reserve()
        try:
            report = SyncReport(status="ok")
            try:
                await self._incremental(slot, report)
            except WorkbenchError as exc:
                log.warning("Wiki sync failed, keeping existing data: %s", exc.message)
                report = SyncReport(status="failed", mode=report.mode, error=exc.message)
            report.finished_at = iso(self._clock())
            await asyncio.to_thread(self._record_status, slot, report)
            return report
        finally:
            self.release(slot)

    async def _incremental(self, slot: int, report: SyncReport) -> None:
        # Freeze the wiki's clock, not ours, before looking at anything.
        started = await self._server_time()
        state, tracked = await asyncio.to_thread(self._take_stock, slot)
        watermark = Watermark.model_validate(state) if state else None
        since = parse_iso(watermark.last_rc_timestamp) if watermark else None
        changes = _Changes()
        if since and started - since <= RETENTION:
            report.mode = "incremental"
            changes = await self._recent_changes(since - OVERLAP, started)
            report.changes_seen = len(changes.rcids)
            suspects = {
                title
                for title in tracked.revids
                if title in changes.touched or title in changes.moved
            }
        else:
            # Nothing to diff against: check the revision of everything held.
            report.mode = "full_verification" if watermark else "initialised"
            report.needs_full_bucket_sync = bool(watermark and tracked.full_buckets)
            suspects = await self._outdated(tracked)

        plan = await self._fetch(tracked, changes, suspects, report)
        if watermark and report.mode == "incremental":
            held = (watermark.last_rc_timestamp, watermark.last_rc_id)
            timestamp, rcid = max(held, changes.newest or held)
            following = Watermark(last_rc_timestamp=timestamp, last_rc_id=rcid)
        else:
            following = Watermark(last_rc_timestamp=iso(started))
        await asyncio.to_thread(self._publish, slot, plan, changes, following, report)

    def _take_stock(self, slot: int) -> tuple[Any, _Tracked]:
        # Only reads, but waits its turn to write: an item that was just being published when
        # this sync began would otherwise be missed, along with the changes made to it.
        with self._publishing(slot) as conn:
            return (
                get_state(conn, WATERMARK),
                _load_tracked(conn, stale_before=self._clock() - HOT_GUIDE_MAX_AGE),
            )

    async def _server_time(self) -> datetime:
        payload = await self._client.wiki(
            {"action": "query", "meta": "siteinfo", "siprop": "general", "curtimestamp": 1}
        )
        if not isinstance(payload.get("curtimestamp"), str):
            raise UpstreamError("The wiki didn't say what time it is")
        return parse_iso(payload["curtimestamp"])

    async def _recent_changes(self, since: datetime, until: datetime) -> _Changes:
        """Every change in the window. Any failed page raises, so nothing is half-read."""
        with self._db.read() as conn:
            seen = {row["rcid"] for row in conn.execute("SELECT rcid FROM sync_seen_changes")}
        changes = _Changes()
        continuation: dict[str, Any] = {}
        while True:
            payload = await self._client.wiki(
                {
                    "action": "query",
                    "list": "recentchanges",
                    "rcdir": "older",
                    "rcstart": iso(until),
                    "rcend": iso(since),
                    "rclimit": 500,
                    "rctype": "edit|new|log",
                    "rcprop": "ids|title|timestamp|loginfo",
                    **continuation,
                }
            )
            for change in _change_list(payload):
                position = (change["timestamp"], change["rcid"])
                changes.newest = max(changes.newest or position, position)
                if change["rcid"] in seen or change["rcid"] in changes.rcids:
                    continue
                changes.rcids[change["rcid"]] = change["timestamp"]
                title = change.get("title")  # absent when a log entry has been hidden
                target = (change.get("logparams") or {}).get("target_title")
                changes.all_titles |= {name for name in (title, target) if name}
                if change.get("ns", 0) != 0 or not title:
                    continue  # talk, files and transcripts only back what is read as it is
                changes.touched.add(title)
                if change.get("logtype") == "move" and target:
                    # Newest first, so what stays is the oldest move away from a title: the one
                    # that took the page held here, if several pages have had that name.
                    changes.moved[title] = _Move(change.get("pageid") or None, target)
                    changes.touched.add(target)
            following = payload.get("continue") or {}
            if not following:
                return changes
            if following == continuation:
                raise UpstreamError("The wiki repeated a page of recent changes")
            continuation = following

    async def _outdated(self, tracked: _Tracked) -> set[str]:
        current = await self._pages.fetch_revids(tracked.revids)
        return {title for title, revid in current.items() if revid != tracked.revids[title]}

    async def _fetch(
        self, tracked: _Tracked, changes: _Changes, suspects: set[str], report: SyncReport
    ) -> _Plan:
        plan = _Plan(renamed=await self._renames(tracked, changes, suspects))

        def current(title: str) -> str:
            return plan.renamed.get(title, title)

        guides = {
            quest for quest, titles in tracked.guides.items() if not titles.isdisjoint(suspects)
        } | tracked.stale_guides
        pages = tracked.pages & suspects
        if guides or pages:
            # The guide's own title says which quest it is for, even after both were moved.
            homes = {q: current(q + QUICK_GUIDE_SUFFIX) for q in guides}
            quests = {
                q: current(q)
                if current(q) != q or home == q + QUICK_GUIDE_SUFFIX
                else home.removesuffix(QUICK_GUIDE_SUFFIX)
                for q, home in homes.items()
            }
            sources = await self._pages.fetch_sources(
                {*homes.values(), *quests.values(), *map(current, pages)}
            )
            for quest in sorted(guides):
                guide_source = sources[homes[quest]]
                if guide_source is None:
                    plan.removed_guides.add(quest)
                    continue
                plan.guides[quest] = parse_quick_guide(
                    sources[quests[quest]], guide_source, quests[quest]
                )
            for title in sorted(pages):
                source = sources[current(title)]
                if source is None:
                    plan.removed_pages.add(title)
                    continue
                plan.pages.append(page_from_source(source))
                if source.title != title:
                    plan.removed_pages.add(title)
        if tracked.is_order_due or tracked.order_page in suspects:
            plan.order = await self._fetch_order(current(tracked.order_page), report)
        for bucket, held in tracked.bucket_pages.items():
            # A complete bucket also wants pages that are new to it.
            is_full = bucket in tracked.full_buckets
            affected = changes.touched if is_full else changes.touched & held
            # Rows of a held page follow it to its new name, which a partial copy never had.
            affected = affected | {current(title) for title in affected & held}
            if affected:
                found = await self._buckets.fetch_where(bucket, "page_name", affected)
                # Bucket ignores case; a page whose name differs only in that isn't in scope.
                rows = [row for row in found if row["page_name"] in affected]
                if rows or affected & held:
                    plan.bucket_rows[bucket] = (affected, rows)
        return plan

    async def _fetch_order(self, title: str, report: SyncReport) -> QuestOrder | None:
        """None, and a warning, if the page can't be used. The saved order is then kept."""
        source = (await self._pages.fetch_sources([title]))[title]
        if source is None:
            report.warnings.append(f"Kept the saved quest order: the wiki has no page '{title}'")
            return None
        order = parse_quest_order(source)
        with self._db.read() as conn:
            held = len(load_quest_order(conn))
        # The bundled one counts too: for a first download, and so that many small losses can't
        # add up to a large one.
        known = max(held, len(golden_quest_order().entries))
        if len(order.entries) >= MIN_ORDER_SHARE * known:
            return order
        report.warnings.append(
            f"Kept the saved quest order: only {len(order.entries)} quests found in '{title}',"
            f" where there were {known}"
        )
        return None

    async def _renames(
        self, tracked: _Tracked, changes: _Changes, suspects: set[str]
    ) -> dict[str, str]:
        """Titles of held pages that now live elsewhere, found by page id.

        Following redirects isn't enough: a move may leave none, and the old title may since
        have been given to a different page.
        """
        held = set(tracked.revids).union(*tracked.bucket_pages.values())
        moves = {old: move for old, move in changes.moved.items() if old in held}
        ids = {old: move.page_id for old, move in moves.items() if move.page_id}
        ids |= {title: tracked.page_ids[title] for title in suspects & set(tracked.page_ids)}
        titles = await self._pages.fetch_titles(ids.values()) if ids else {}
        renamed = {title: titles[page_id] or title for title, page_id in ids.items()}
        for old, move in moves.items():
            if move.page_id is None:
                renamed.setdefault(old, move.target)
        return {old: new for old, new in renamed.items() if new != old}

    def _publish_guides(self, conn: sqlite3.Connection, plan: _Plan, report: SyncReport) -> None:
        """To be called with the catalogue up to date, as that says what was removed."""
        usable = []
        for quest, guide in plan.guides.items():
            if removed_title(conn, guide.titles | {quest}):
                plan.removed_guides.add(quest)  # whatever there is to read under that name
            elif may_replace(conn, quest, guide):
                usable.append(guide)
                if guide.quest_page != quest:
                    plan.removed_guides.add(quest)
            else:
                report.warnings.append(
                    f"Kept the cached guide for {quest}: no steps found in the new"
                )
                note_titles(conn, quest, guide.overview_page, guide)
        for quest in plan.removed_guides:
            delete_guide(conn, quest)
        for guide in usable:
            save_guide(conn, guide, origin="wiki", fetched_at=self._clock())
        report.guides_refreshed = [guide.quest_page for guide in usable]

    def _publish(
        self,
        slot: int,
        plan: _Plan,
        changes: _Changes,
        watermark: Watermark,
        report: SyncReport,
    ) -> None:
        now = self._clock()
        with self._publishing(slot) as conn:
            for title in plan.removed_pages:
                delete_page(conn, title)
            for page in plan.pages:
                save_page(conn, page, fetched_at=now)
            if plan.order:
                save_quest_order(conn, plan.order, origin="wiki", fetched_at=now)
            for bucket, (scope, rows) in plan.bucket_rows.items():
                report.bucket_rows[bucket] = replace_bucket_scope(
                    conn, bucket, "page_name", scope, rows
                )
            self._publish_guides(conn, plan, report)
            if report.mode == "incremental":
                delete_articles(conn, changes.all_titles)
            else:
                delete_all_articles(conn)  # nobody knows which of them have changed
            for old, move in changes.moved.items():
                add_alias(conn, old, plan.renamed.get(old, move.target), "move")
            conn.executemany(
                "INSERT OR IGNORE INTO sync_seen_changes (rcid, changed_at) VALUES (?, ?)",
                changes.rcids.items(),
            )
            # Only ids inside the next overlap window can ever be seen again.
            horizon = parse_iso(watermark.last_rc_timestamp) - 2 * OVERLAP
            conn.execute("DELETE FROM sync_seen_changes WHERE changed_at < ?", (iso(horizon),))
            set_state(conn, WATERMARK, watermark.model_dump())
            if report.needs_full_bucket_sync:
                _mark_buckets_stale(conn)
        refreshed = [*plan.pages, *([plan.order] if plan.order else [])]
        report.pages_refreshed = list(dict.fromkeys(page.page_name for page in refreshed))
        report.removed = sorted(plan.removed_guides | plan.removed_pages)

    # ----------------------------------------------------------------- bucket catalogue

    async def sync_buckets(self, names: Iterable[str], *, slot: int | None = None) -> SyncReport:
        """Download whole buckets. Each is published only once all its pages have arrived.

        ``slot`` is from ``reserve``, for callers who had to know beforehand that this will run.
        """
        if slot is None:
            slot = self.reserve()
        try:
            report = SyncReport(status="ok")
            try:
                started = await self._server_time()
                for name in names:
                    rows = await self._buckets.fetch_all(name)
                    report.bucket_rows[name] = await asyncio.to_thread(
                        self._publish_bucket, slot, name, rows, started
                    )
                    if name == QUESTS:
                        await self._sync_order(slot, report)
            except WorkbenchError as exc:
                log.warning("Bucket sync stopped: %s", exc.message)
                report.status, report.error = "failed", exc.message
            report.finished_at = iso(self._clock())
            await asyncio.to_thread(self._record_status, slot, report)
            return report
        finally:
            self.release(slot)

    async def _sync_order(self, slot: int, report: SyncReport) -> None:
        """The catalogue is useful without it, so a failure here is only worth a warning."""
        with self._db.read() as conn:
            held = quest_order_state(conn)
        try:
            order = await self._fetch_order(held.page_name if held else OPTIMAL_ORDER_PAGE, report)
        except WorkbenchError as exc:
            report.warnings.append(f"Kept the saved quest order: {exc.message}")
            return
        if order is None:
            return

        def publish() -> None:
            with self._publishing(slot) as conn:
                save_quest_order(conn, order, origin="wiki", fetched_at=self._clock())

        await asyncio.to_thread(publish)
        report.pages_refreshed.append(order.page_name)

    def _publish_bucket(self, slot: int, name: str, rows: list[Row], started: datetime) -> int:
        with self._publishing(slot) as conn:
            count = replace_bucket(conn, name, rows)
            set_state(
                conn,
                f"bucket:{name}",
                {"coverage": "full", "origin": "wiki", "synced_at": iso(started)},
            )
            # Edits made while the pages were downloading fall after `started`.
            if get_state(conn, WATERMARK) is None:
                set_state(conn, WATERMARK, Watermark(last_rc_timestamp=iso(started)).model_dump())
        return count

    # ----------------------------------------------------------------- on demand

    async def fetch_item(self, name: str) -> dict[str, int]:
        """Pull everything the wiki has about one item that the catalogues here may lack.

        Raises ``InvalidStateError`` if a sync is running, or begins before this is done.
        """
        self._refuse_if_running()
        generation = self._generation
        # "Super restore (4)" lives on the page "Super restore"; either may be asked for.
        variants = await self._buckets.fetch_where("infobox_item", "item_name", [name])
        pages = {row["page_name"] for row in variants} or {name}
        items = await self._buckets.fetch_where("infobox_item", "page_name", pages)
        # Recipes and disassembly go by page, shops and drops by item. All the page's variants
        # are wanted: from now on they count as known, and nobody will ask about them again.
        names = pages | {name} | {row["item_name"] for row in items if row.get("item_name")}
        lacking = self._lacking(items)
        fetched: dict[str, tuple[set[str], list[Row]]] = {}
        if "infobox_item" in lacking:
            fetched["infobox_item"] = (pages, items)
        for bucket in ("recipe", "storeline", "disassembly", "dropsline"):
            if bucket in lacking:
                column = BUCKETS[bucket].item_column
                scope = pages if column == "page_name" else names
                fetched[bucket] = (scope, await self._buckets.fetch_where(bucket, column, scope))

        def publish() -> dict[str, int]:
            with self._publishing(generation) as conn:
                return {
                    bucket: _merge_partial(conn, bucket, scope, rows, self._clock())
                    for bucket, (scope, rows) in fetched.items()
                    # An empty answer usually means a misspelt name; don't erase what we have.
                    if rows
                }

        return await asyncio.to_thread(publish)

    def _lacking(self, items: list[Row]) -> set[str]:
        """The buckets that may not have everything about these items."""
        with self._db.read() as conn:
            for row in items:
                key = (row["page_name"], row.get("item_name") or row["page_name"])
                query = "SELECT 1 FROM items WHERE page_name = ? AND item_name = ?"
                if conn.execute(query, key).fetchone() is None:
                    return set(BUCKET_TABLES)  # it is newer than even a complete catalogue
            states = {name: get_state(conn, f"bucket:{name}") or {} for name in BUCKET_TABLES}
        return {name for name, state in states.items() if state.get("coverage") != "full"}

    async def fetch_guide(self, quest: str) -> QuickGuide:
        """A live copy, saved only once it is known to have steps to follow, or subquests that do.

        A guide that can't be read leaves the saved copy, if any, as the one in use. Quests that
        were removed from the game are refused, whether asked for directly or by a redirect of
        either page. A saved copy then says so too, and isn't used any more. It also keeps up with
        where the pages lead if there is nothing else to be had from them.
        """
        quest = quest.removesuffix(QUICK_GUIDE_SUFFIX)
        with self._db.read() as conn:
            if is_removed_quest(conn, quest):
                raise _removed(quest)
        overview, source = await self._pages.fetch_guide_sources(quest)
        overview_page = overview.title if overview else None
        guide = parse_quick_guide(overview, source, quest) if source else None

        def publish() -> QuickGuide | NotFoundError:
            with self._db.write() as conn:
                # Also by the name that was asked for: that may have been removed since.
                titles = {quest, overview_page or quest} | (guide.titles if guide else set())
                removed = removed_title(conn, titles)
                if removed or guide is None or not may_replace(conn, quest, guide):
                    note_titles(conn, quest, overview_page, guide)
                    if removed:
                        return _removed(removed)
                    if guide is None:
                        return NotFoundError(f"The wiki has no quick guide for '{quest}'")
                    return NotFoundError(
                        f"The quick guide for {guide.quest_page} has no checklist to follow"
                    )
                if guide.quest_page != quest:
                    delete_guide(conn, quest)  # from when it still had pages of its own
                save_guide(conn, guide, origin="wiki", fetched_at=self._clock())
                # Where the two pages lead to different quests, the title is a name of neither.
                if guide.quest_page != quest and guide.overview_page in (None, guide.quest_page):
                    add_alias(conn, quest, guide.quest_page, "redirect")
                return guide

        result = await asyncio.to_thread(publish)
        if isinstance(result, NotFoundError):
            raise result  # out here, as in there it would undo the notes
        return result

    async def fetch_page(self, title: str) -> WikiPage:
        page = await self._pages.fetch_page(title)

        def publish() -> None:
            with self._db.write() as conn:
                save_page(conn, page, fetched_at=self._clock())
                if page.page_name != title:
                    add_alias(conn, title, page.page_name, "redirect")

        await asyncio.to_thread(publish)
        return page

    async def read_article(self, title: str) -> WikiArticle:
        """A page as the wiki shows it, from the cache if that was filled lately enough.

        Old is better than nothing: if the wiki can't be reached, any saved copy will do.
        """
        saved = await asyncio.to_thread(self._load_article, title)
        if saved and self._clock() - saved.fetched_at < ARTICLE_MAX_AGE:
            return _article(saved, from_cache=True)
        generation = self._generation
        read = _Read(title, next(self._read_numbers))
        self._reads.append(read)
        try:
            page = await self._pages.fetch_rendered(title)
            fetched = SavedArticle(page, self._clock())
            try:
                newest = await asyncio.to_thread(self._keep_article, read, fetched, generation)
            except InvalidStateError:
                # A sync that began or ended meanwhile may have used up the news of a change to
                # it. It can still be read, but not kept.
                newest = await asyncio.to_thread(self._later_revision, page) or fetched
        except UpstreamError:
            if saved:
                return _article(saved, from_cache=True)
            raise
        finally:
            read.is_over = True
            self._reads.remove(read)
        return _article(newest, from_cache=newest is not fetched)

    def _keep_article(self, read: _Read, fetched: SavedArticle, generation: int) -> SavedArticle:
        """Saves it unless something newer has been saved, and returns the newest there is."""
        page = fetched.page
        with self._publishing(generation) as conn:
            # The wiki's servers aren't all equally up to date. One that is behind can answer long
            # after a later revision was saved, so also before this read began. Where it says that
            # the title leads isn't kept either: that can be just as old.
            if later := load_later_revision(conn, page):
                return later
            # If its task was cancelled, nobody has told it of what was saved since then.
            if read.is_over or read.is_outdated(page):
                return read.newer_copy(page) or fetched
            save_article(conn, page, asked_for=read.asked_for, fetched_at=fetched.fetched_at)
            for other in list(self._reads):
                if other is not read:
                    titles = {page.page, read.asked_for}
                    other.saved_meanwhile.append((read.number, titles, fetched))
            return fetched

    def _later_revision(self, page: RenderedPage) -> SavedArticle | None:
        with self._db.read() as conn:
            return load_later_revision(conn, page)

    def _load_article(self, title: str) -> SavedArticle | None:
        with self._db.read() as conn:
            return load_article(conn, title)

    # ----------------------------------------------------------------- status

    def history(self) -> tuple[Watermark | None, SyncReport | None]:
        """How far the changes have been followed, and how the last sync of any kind went."""
        with self._db.read() as conn:
            watermark, report = get_state(conn, WATERMARK), get_state(conn, STATUS)
        return (
            Watermark.model_validate(watermark) if watermark else None,
            SyncReport.model_validate(report) if report else None,
        )

    def status(self) -> SyncStatus:
        with self._db.read() as conn:

            def count(table: str) -> int:
                return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]

            return SyncStatus(
                running=self.is_running,
                watermark=get_state(conn, WATERMARK),
                last_sync=get_state(conn, STATUS),
                buckets={
                    name: BucketStatus(
                        **(get_state(conn, f"bucket:{name}") or {}), rows=count(spec.table)
                    )
                    for name, spec in BUCKET_TABLES.items()
                },
                guides=count("quest_quick_guides"),
                pages=count("wiki_pages"),
                teleports=count("teleports"),
            )

    def _record_status(self, slot: int, report: SyncReport) -> None:
        with self._publishing(slot) as conn:
            set_state(conn, STATUS, report.model_dump())

    def _refuse_if_running(self) -> None:
        if self._is_reserved:
            raise InvalidStateError("A wiki sync is already running")


def _article(saved: SavedArticle, *, from_cache: bool) -> WikiArticle:
    page = saved.page
    return WikiArticle(
        title=page.title,
        page=page.page,
        revid=page.revid,
        url=wiki_url(page.page),
        sections=page.sections,
        html=page.html,
        fetched_at=iso(saved.fetched_at),
        from_cache=from_cache,
    )


def _removed(quest: str) -> NotFoundError:
    return NotFoundError(f"{quest} was removed from the game")


def _change_list(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """An answer without a list is a fault, not a quiet hour: the watermark must not move."""
    query = payload.get("query")
    changes = query.get("recentchanges") if isinstance(query, dict) else None
    if not isinstance(changes, list) or not all(
        isinstance(change, dict)
        and isinstance(change.get("rcid"), int)
        and isinstance(change.get("timestamp"), str)
        for change in changes
    ):
        raise UpstreamError("The wiki's list of recent changes is malformed")
    return changes


def _mark_buckets_stale(conn: sqlite3.Connection) -> None:
    for name in BUCKET_TABLES:
        state = get_state(conn, f"bucket:{name}")
        if state and state.get("coverage") == "full":
            set_state(conn, f"bucket:{name}", {**state, "is_stale": True})


def _merge_partial(
    conn: sqlite3.Connection,
    bucket: str,
    scope: set[str],
    rows: list[Row],
    now: datetime,
) -> int:
    count = replace_bucket_scope(conn, bucket, BUCKETS[bucket].item_column, scope, rows)
    state = get_state(conn, f"bucket:{bucket}") or {}
    if state.get("coverage") != "full":
        set_state(
            conn,
            f"bucket:{bucket}",
            {"origin": "wiki", **state, "coverage": "partial", "synced_at": iso(now)},
        )
    return count


def _load_tracked(conn: sqlite3.Connection, *, stale_before: datetime) -> _Tracked:
    revids: dict[str, int | None] = {}
    page_ids: dict[str, int] = {}
    guides: dict[str, set[str]] = {}
    stale: set[str] = set()

    def hold(title: str, revid: int | None) -> None:
        """Of several copies, the older one is the one that shows a change. None is for a page
        that wasn't there, or isn't known: whatever is there now counts as a change."""
        held = revids.get(title, revid)
        revids[title] = None if held is None or revid is None else min(held, revid)

    for row in conn.execute("SELECT * FROM quest_quick_guides"):
        quest = row["quest_page"]
        by_guide, by_overview = {quest + QUICK_GUIDE_SUFFIX, row["guide_title"]}, {quest}
        if row["overview_page"]:
            by_overview.add(row["overview_page"])
        guides[quest] = by_guide | by_overview
        for title in by_guide:
            hold(title, row["source_revid"])
        for title in by_overview:
            hold(title, row["quest_revid"])
        if row["source_page_id"]:
            page_ids[row["guide_title"]] = row["source_page_id"]
        if row["parser_version"] != PARSER_VERSION or parse_iso(row["fetched_at"]) < stale_before:
            stale.add(row["quest_page"])
    pages = set()
    for row in conn.execute("SELECT page_name, page_id, revid FROM wiki_pages"):
        page_ids[row["page_name"]] = row["page_id"]
        pages.add(row["page_name"])
        revids.setdefault(row["page_name"], row["revid"])
    states = {name: get_state(conn, f"bucket:{name}") or {} for name in BUCKET_TABLES}
    full_buckets = {name for name, state in states.items() if state.get("coverage") == "full"}
    order = quest_order_state(conn)
    is_order_due = False
    if order:
        page_ids[order.page_name] = order.page_id
        # It may be saved as a page too. The older revision is the one that shows a change.
        revids[order.page_name] = min(order.revid, revids.get(order.page_name) or order.revid)
        is_order_due = (
            order.parser_version != ORDER_PARSER_VERSION
            or parse_iso(order.fetched_at) < stale_before
        )
    # A complete catalogue goes with the wiki's own order, not with none or the bundled one.
    if QUESTS in full_buckets and (order is None or order.origin != "wiki"):
        is_order_due = True
    return _Tracked(
        guides=guides,
        pages=pages,
        revids=revids,
        page_ids=page_ids,
        stale_guides=stale,
        bucket_pages={
            name: {r[0] for r in conn.execute(f"SELECT DISTINCT page_name FROM {spec.table}")}
            for name, spec in BUCKET_TABLES.items()
            if states[name]
        },
        full_buckets=full_buckets,
        order_page=order.page_name if order else OPTIMAL_ORDER_PAGE,
        is_order_due=is_order_due,
    )
