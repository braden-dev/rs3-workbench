"""Keeping ``knowledge.db`` fresh without re-downloading the wiki.

``recentchanges`` says which pages *may* matter; revision ids and content hashes say whether
they really changed. A page that was moved is found again by its id, and only an explicit
"missing" from the wiki counts as a deletion: an answer with gaps in it is a failed sync.

Each sync does all of its network work first and then publishes in one ``knowledge.db``
transaction together with the watermark, so a failure at any point leaves the previous data
intact and the same window is replayed next time.
"""

import asyncio
import logging
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field

from rs3_workbench.adapters.wiki_bucket import BUCKETS, BucketClient, Row
from rs3_workbench.adapters.wiki_http import PoliteClient
from rs3_workbench.adapters.wiki_pages import (
    PARSER_VERSION,
    QUICK_GUIDE_SUFFIX,
    PageSource,
    QuickGuide,
    WikiPage,
    WikiPages,
    page_from_source,
    parse_quick_guide,
)
from rs3_workbench.clock import Clock, iso, parse_iso, utcnow
from rs3_workbench.core.view import View
from rs3_workbench.db.connection import Database
from rs3_workbench.db.guides import delete_guide, delete_page, save_guide, save_page
from rs3_workbench.db.knowledge import (
    BUCKET_TABLES,
    add_alias,
    get_state,
    replace_bucket,
    replace_bucket_scope,
    set_state,
)
from rs3_workbench.errors import InvalidStateError, NotFoundError, UpstreamError, WorkbenchError

log = logging.getLogger(__name__)

OVERLAP = timedelta(minutes=10)
# MediaWiki prunes recentchanges after about this long, so an older watermark proves nothing.
RETENTION = timedelta(days=30)
# Template and Lua edits don't bump a page's revision; re-reading old guides catches those.
HOT_GUIDE_MAX_AGE = timedelta(days=7)

WATERMARK = "rc_watermark"
STATUS = "last_sync"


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


class SyncStatus(BaseModel):
    running: bool
    watermark: Watermark | None
    last_sync: SyncReport | None
    buckets: dict[str, BucketStatus]
    guides: int
    pages: int
    teleports: int


@dataclass
class _Tracked:
    """What is held locally, i.e. what a wiki change could possibly affect."""

    guides: set[str]
    pages: set[str]
    revids: dict[str, int | None]
    # Title -> page id, where known.
    page_ids: dict[str, int]
    stale_guides: set[str]
    bucket_pages: dict[str, set[str]]
    full_buckets: set[str]


@dataclass(frozen=True)
class _Move:
    page_id: int | None
    target: str


@dataclass
class _Changes:
    rcids: dict[int, str] = field(default_factory=dict)
    touched: set[str] = field(default_factory=set)
    moved: dict[str, _Move] = field(default_factory=dict)
    newest: tuple[str, int] | None = None


@dataclass
class _Plan:
    guides: list[QuickGuide] = field(default_factory=list)
    pages: list[WikiPage] = field(default_factory=list)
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
        self._running = asyncio.Lock()

    @property
    def is_running(self) -> bool:
        return self._running.locked()

    # ------------------------------------------------------------------ incremental

    async def run_incremental(self) -> SyncReport:
        self._refuse_if_running()
        async with self._running:
            report = SyncReport(status="ok")
            try:
                await self._incremental(report)
            except WorkbenchError as exc:
                log.warning("Wiki sync failed, keeping existing data: %s", exc.message)
                report = SyncReport(status="failed", mode=report.mode, error=exc.message)
            report.finished_at = iso(self._clock())
            await asyncio.to_thread(self._record_status, report)
            return report

    async def _incremental(self, report: SyncReport) -> None:
        # Freeze the wiki's clock, not ours, before looking at anything.
        started = await self._server_time()
        with self._db.read() as conn:
            state = get_state(conn, WATERMARK)
            tracked = _load_tracked(conn, stale_before=self._clock() - HOT_GUIDE_MAX_AGE)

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
        await asyncio.to_thread(self._publish, plan, changes, following, report)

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
                if change.get("ns", 0) != 0 or not title:
                    continue  # talk, files and transcripts never back anything held here
                changes.touched.add(title)
                target = (change.get("logparams") or {}).get("target_title")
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
            quest
            for quest in tracked.guides
            if quest in suspects or quest + QUICK_GUIDE_SUFFIX in suspects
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
                self._plan_guide(quest, sources[quests[quest]], sources[homes[quest]], plan, report)
            for title in sorted(pages):
                source = sources[current(title)]
                if source is None:
                    plan.removed_pages.add(title)
                    continue
                plan.pages.append(page_from_source(source))
                if source.title != title:
                    plan.removed_pages.add(title)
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

    @staticmethod
    def _plan_guide(
        quest: str,
        quest_source: PageSource | None,
        source: PageSource | None,
        plan: _Plan,
        report: SyncReport,
    ) -> None:
        if source is None:
            plan.removed_guides.add(quest)
            return
        guide = parse_quick_guide(quest_source, source)
        if not guide.is_usable:
            # Better an old guide than an empty one: this is an unfamiliar layout, not an edit.
            report.warnings.append(f"Kept the cached guide for {quest}: no steps found in the new")
            return
        plan.guides.append(guide)
        if guide.quest_page != quest:
            plan.removed_guides.add(quest)

    def _publish(
        self, plan: _Plan, changes: _Changes, watermark: Watermark, report: SyncReport
    ) -> None:
        now = self._clock()
        with self._db.write() as conn:
            for quest in plan.removed_guides:
                delete_guide(conn, quest)
            for title in plan.removed_pages:
                delete_page(conn, title)
            for guide in plan.guides:
                save_guide(conn, guide, origin="wiki", fetched_at=now)
            for page in plan.pages:
                save_page(conn, page, fetched_at=now)
            for bucket, (scope, rows) in plan.bucket_rows.items():
                report.bucket_rows[bucket] = replace_bucket_scope(
                    conn, bucket, "page_name", scope, rows
                )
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
        report.guides_refreshed = [guide.quest_page for guide in plan.guides]
        report.pages_refreshed = [page.page_name for page in plan.pages]
        report.removed = sorted(plan.removed_guides | plan.removed_pages)

    # ----------------------------------------------------------------- bucket catalogue

    async def sync_buckets(self, names: Iterable[str]) -> SyncReport:
        """Download whole buckets. Each is published only once all its pages have arrived."""
        self._refuse_if_running()
        async with self._running:
            report = SyncReport(status="ok")
            try:
                started = await self._server_time()
                for name in names:
                    rows = await self._buckets.fetch_all(name)
                    report.bucket_rows[name] = await asyncio.to_thread(
                        self._publish_bucket, name, rows, started
                    )
            except WorkbenchError as exc:
                log.warning("Bucket sync stopped: %s", exc.message)
                report.status, report.error = "failed", exc.message
            report.finished_at = iso(self._clock())
            await asyncio.to_thread(self._record_status, report)
            return report

    def _publish_bucket(self, name: str, rows: list[Row], started: datetime) -> int:
        with self._db.write() as conn:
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
        """Pull everything the wiki has about one item, for catalogues not fully synced."""
        with self._db.read() as conn:
            complete = {
                bucket
                for bucket in BUCKET_TABLES
                if (get_state(conn, f"bucket:{bucket}") or {}).get("coverage") == "full"
            }
        # "Super restore (4)" lives on the page "Super restore"; recipes use the page name.
        variants = await self._buckets.fetch_where("infobox_item", "item_name", [name])
        pages = {row["page_name"] for row in variants} or {name}
        fetched: dict[str, tuple[set[str], list[Row]]] = {}
        for bucket in ("infobox_item", "recipe", "storeline", "disassembly", "dropsline"):
            if bucket in complete:
                continue
            column = BUCKETS[bucket].item_column
            scope = pages if column == "page_name" else pages | {name}
            fetched[bucket] = (scope, await self._buckets.fetch_where(bucket, column, scope))

        def publish() -> dict[str, int]:
            with self._db.write() as conn:
                return {
                    bucket: _merge_partial(conn, bucket, scope, rows, self._clock())
                    for bucket, (scope, rows) in fetched.items()
                    # An empty answer usually means a misspelt name; don't erase what we have.
                    if rows
                }

        return await asyncio.to_thread(publish)

    async def fetch_guide(self, quest: str) -> QuickGuide:
        """A live copy, saved only once it is known to have steps to follow.

        A guide that can't be read leaves the saved copy, if any, as the one in use.
        """
        guide = await self._pages.fetch_guide(quest)
        if not guide.is_usable:
            raise NotFoundError(
                f"The quick guide for {guide.quest_page} has no checklist to follow"
            )

        def publish() -> None:
            with self._db.write() as conn:
                save_guide(conn, guide, origin="wiki", fetched_at=self._clock())
                if guide.quest_page != quest:
                    add_alias(conn, quest, guide.quest_page, "redirect")

        await asyncio.to_thread(publish)
        return guide

    async def fetch_page(self, title: str) -> WikiPage:
        page = await self._pages.fetch_page(title)

        def publish() -> None:
            with self._db.write() as conn:
                save_page(conn, page, fetched_at=self._clock())
                if page.page_name != title:
                    add_alias(conn, title, page.page_name, "redirect")

        await asyncio.to_thread(publish)
        return page

    # ----------------------------------------------------------------- status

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

    def _record_status(self, report: SyncReport) -> None:
        with self._db.write() as conn:
            set_state(conn, STATUS, report.model_dump())

    def _refuse_if_running(self) -> None:
        if self._running.locked():
            raise InvalidStateError("A wiki sync is already running")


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
    guides: set[str] = set()
    stale: set[str] = set()
    for row in conn.execute("SELECT * FROM quest_quick_guides"):
        guides.add(row["quest_page"])
        revids[row["guide_title"]] = row["source_revid"]
        if row["source_page_id"]:
            page_ids[row["guide_title"]] = row["source_page_id"]
        if row["quest_revid"] is not None:
            revids[row["quest_page"]] = row["quest_revid"]
        if row["parser_version"] != PARSER_VERSION or parse_iso(row["fetched_at"]) < stale_before:
            stale.add(row["quest_page"])
    pages = set()
    for row in conn.execute("SELECT page_name, page_id, revid FROM wiki_pages"):
        page_ids[row["page_name"]] = row["page_id"]
        pages.add(row["page_name"])
        revids.setdefault(row["page_name"], row["revid"])
    states = {name: get_state(conn, f"bucket:{name}") or {} for name in BUCKET_TABLES}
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
        full_buckets={name for name, state in states.items() if state.get("coverage") == "full"},
    )
