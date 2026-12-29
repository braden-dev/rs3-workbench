"""Syncs, automatic checks and item fetches that happen at the same time."""

import asyncio
import contextlib
import threading
from collections import Counter
from collections.abc import AsyncIterator, Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

import pytest

from rs3_workbench.adapters.wiki_bucket import BUCKETS, BucketClient, Row
from rs3_workbench.api.routes.sync import BucketRequest, full_buckets
from rs3_workbench.clock import iso
from rs3_workbench.config import Settings
from rs3_workbench.core.accounts import Account, AccountContext
from rs3_workbench.core.acquisition import AcquisitionResolver
from rs3_workbench.core.entities import EntityResolver
from rs3_workbench.db.connection import Database, open_knowledge
from rs3_workbench.db.knowledge import BUCKET_TABLES
from rs3_workbench.errors import InvalidStateError
from rs3_workbench.llm.tool_registry import ToolContext
from rs3_workbench.modules.items.tools import ItemArgs, find_item
from rs3_workbench.services import Services, build_services
from rs3_workbench.sync import incremental
from rs3_workbench.sync.incremental import WikiSync
from tests.fakes import Client, FakeClock, FakeUpstream, FakeWiki, serve_catalogues, sync_with


@pytest.fixture
def wiki(wiki: FakeWiki, upstream: FakeUpstream) -> FakeWiki:
    wiki.buckets = {name: [] for name in BUCKETS}
    serve_catalogues(wiki)
    upstream.handlers["runescape.wiki"] = wiki.answer
    return wiki


def item(page: str, value: int = 1, name: str | None = None) -> Row:
    return {"page_name": page, "item_name": name or page, "item_id": [value], "value": value}


def values(knowledge: Database) -> dict[str, int]:
    with knowledge.read() as conn:
        rows = conn.execute("SELECT item_name, value FROM items").fetchall()
    assert len({row["item_name"] for row in rows}) == len(rows)
    return {row["item_name"]: row["value"] for row in rows}


class PausingBuckets(BucketClient):
    """Stops once between two requests: after the item's infobox has been read."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.armed = False
        self.paused = asyncio.Event()
        self.resume = asyncio.Event()

    async def fetch_where(self, bucket: str, column: str, values: Iterable[str]) -> list[Row]:
        if self.armed and bucket == "recipe":
            self.armed = False
            self.paused.set()
            await self.resume.wait()
        return await super().fetch_where(bucket, column, values)


@pytest.fixture
def pausing(knowledge: Database, wiki: FakeWiki, clock: FakeClock) -> WikiSync:
    return sync_with(knowledge, wiki, clock, PausingBuckets)


async def start_fetch(sync: WikiSync, name: str) -> "asyncio.Task[dict[str, int]]":
    buckets = sync._buckets
    assert isinstance(buckets, PausingBuckets)
    buckets.armed = True
    fetch = asyncio.create_task(sync.fetch_item(name))
    await asyncio.wait_for(buckets.paused.wait(), 5)
    return fetch


def finish(sync: WikiSync) -> None:
    sync._buckets.resume.set()  # type: ignore[attr-defined]


# ------------------------------------------------------------- an item fetch and a sync


async def test_a_late_fetch_doesnt_undo_a_newer_download(
    pausing: WikiSync, knowledge: Database, wiki: FakeWiki
) -> None:
    wiki.buckets["infobox_item"] = [item("Nova", 1)]
    fetch = await start_fetch(pausing, "Nova")
    wiki.buckets["infobox_item"] = [item("Nova", 2)]
    assert (await pausing.sync_buckets(["infobox_item"])).status == "ok"
    finish(pausing)
    with pytest.raises(InvalidStateError):
        await fetch
    assert values(knowledge) == {"Nova": 2}
    assert pausing.status().buckets["infobox_item"].coverage == "full"


async def test_a_late_fetch_doesnt_undo_a_newer_check(
    pausing: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    wiki.buckets["infobox_item"] = [item("Nova", 1)]
    await pausing.fetch_item("Nova")
    await pausing.run_incremental()
    clock.advance(hours=1)

    fetch = await start_fetch(pausing, "Nova")
    wiki.buckets["infobox_item"] = [item("Nova", 2)]
    wiki.change(1, "Nova")
    assert (await pausing.run_incremental()).changes_seen == 1
    finish(pausing)
    with pytest.raises(InvalidStateError):
        await fetch
    # Nothing would have put it right: the change has been dealt with.
    assert (await pausing.run_incremental()).changes_seen == 0
    assert values(knowledge) == {"Nova": 2}


async def test_a_fetch_doesnt_publish_into_a_sync_that_has_begun(
    pausing: WikiSync, knowledge: Database, wiki: FakeWiki
) -> None:
    """That sync has already looked at what is held, and wouldn't follow changes to more."""
    wiki.buckets["infobox_item"] = [item("Nova")]
    fetch = await start_fetch(pausing, "Nova")
    slot = pausing.reserve()
    finish(pausing)
    with pytest.raises(InvalidStateError):
        await fetch
    with pytest.raises(InvalidStateError):
        await pausing.fetch_item("Nova")
    assert values(knowledge) == {}
    pausing.release(slot)
    await pausing.fetch_item("Nova")
    assert values(knowledge) == {"Nova": 1}


async def test_a_sync_takes_a_fetch_that_is_being_published_into_account(
    sync: WikiSync,
    knowledge: Database,
    wiki: FakeWiki,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await sync.run_incremental()
    clock.advance(hours=1)
    wiki.buckets["infobox_item"] = [item("Nova", 1)]
    writing, go_on = threading.Event(), threading.Event()
    merge = incremental._merge_partial

    def slow_merge(*args: Any) -> int:
        writing.set()
        assert go_on.wait(5)
        return merge(*args)

    monkeypatch.setattr(incremental, "_merge_partial", slow_merge)
    fetch = asyncio.create_task(sync.fetch_item("Nova"))
    assert await asyncio.to_thread(writing.wait, 5)
    wiki.buckets["infobox_item"] = [item("Nova", 2)]
    wiki.change(1, "Nova")
    check = asyncio.create_task(sync.run_incremental())
    await asyncio.sleep(0.05)  # as far as it gets while the fetch is still writing
    go_on.set()
    await fetch
    assert (await check).status == "ok"
    assert values(knowledge) == {"Nova": 2}


class Writes:
    """Watches a database's write transactions come and go."""

    def __init__(self, db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
        self.asked, self.over = threading.Event(), threading.Event()
        write = db.write

        @contextlib.contextmanager
        def watched() -> Iterator[Any]:
            self.asked.set()
            try:
                with write() as conn:
                    yield conn
            finally:
                self.over.set()

        self.hold = write
        monkeypatch.setattr(db, "write", watched)


@pytest.mark.parametrize("work", ["fetch", "download"])
async def test_a_cancelled_task_leaves_no_thread_that_publishes_later(
    sync: WikiSync,
    knowledge: Database,
    wiki: FakeWiki,
    monkeypatch: pytest.MonkeyPatch,
    work: str,
) -> None:
    wiki.buckets["infobox_item"] = [item("Nova")]
    writes = Writes(knowledge, monkeypatch)
    with writes.hold():  # so the thread has to wait
        task = asyncio.create_task(
            sync.fetch_item("Nova") if work == "fetch" else sync.sync_buckets(["infobox_item"])
        )
        assert await asyncio.to_thread(writes.asked.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert sync.is_running is False
        if work == "fetch":
            sync.release(sync.reserve())  # a sync comes and goes
    assert await asyncio.to_thread(writes.over.wait, 5)
    assert values(knowledge) == {}


async def test_ask_uses_what_the_sync_in_its_way_has_brought(
    pausing: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    player = Account(
        id="a", rsn="Main A", account_mode="main", is_members=True, created_at=iso(clock())
    )
    ctx = ToolContext(account=AccountContext(account=player), now=clock())
    wiki.buckets["infobox_item"] = [item("Nova")]
    buckets = pausing._buckets
    assert isinstance(buckets, PausingBuckets)
    buckets.armed = True
    answer = asyncio.create_task(
        find_item(
            ctx,
            ItemArgs(item="Nova"),
            EntityResolver(knowledge),
            AcquisitionResolver(knowledge, clock),
            lambda *_: set(),
            pausing,
        )
    )
    await asyncio.wait_for(buckets.paused.wait(), 5)
    await pausing.sync_buckets(["infobox_item"])
    finish(pausing)
    (card,) = await answer
    assert "Buy on the Grand Exchange" in card.facts[0]


def test_the_api_says_when_a_sync_is_in_the_way(
    boot: Callable[..., Client], wiki: FakeWiki
) -> None:
    client = boot()
    sync = client.http.app.state.services.sync  # type: ignore[attr-defined]
    slot = sync.reserve()
    for path in ("/items/fetch", "/sync/incremental", "/sync/buckets"):
        error = client.post(path, 409, params={"item": "Nova"})["error"]
        assert error["code"] == "invalid_state"
    assert wiki.queries == []
    sync.release(slot)
    client.post("/items/fetch", params={"item": "Nova"})


# ---------------------------------------------------- a manual download and an automatic check


@pytest.fixture
async def services(
    make_settings: Callable[..., Settings], wiki: FakeWiki, upstream: FakeUpstream, clock: FakeClock
) -> AsyncIterator[Services]:
    """With an automatic check that is due."""
    services = build_services(
        make_settings(auto_sync_hours=24), clock=clock, upstream_transport=upstream
    )
    await services.sync.run_incremental()
    clock.advance(hours=25)
    wiki.buckets["infobox_item"] = [item("Nova")]
    wiki.queries.clear()
    yield services
    await services.aclose()


async def in_background(services: Services) -> None:
    await asyncio.wait_for(asyncio.gather(*services._background), 5)


async def test_an_accepted_download_keeps_its_turn(services: Services, wiki: FakeWiki) -> None:
    accepted, _ = await asyncio.gather(
        full_buckets(services, BucketRequest()), services.auto_sync.check()
    )
    assert accepted == {"status": "started"}
    await in_background(services)
    assert values(services.knowledge) == {"Nova": 1}
    assert {b.coverage for b in services.sync.status().buckets.values()} == {"full"}
    assert wiki.count("recentchanges") == 0  # the check stood back
    assert services.sync.is_running is False


async def test_a_download_that_comes_second_is_refused(services: Services, wiki: FakeWiki) -> None:
    _, refused = await asyncio.gather(
        services.auto_sync.check(),
        full_buckets(services, BucketRequest()),
        return_exceptions=True,
    )
    assert isinstance(refused, InvalidStateError)
    assert services._background == set()
    assert wiki.count("recentchanges") == 1
    assert services.sync.is_running is False
    assert await full_buckets(services, BucketRequest()) == {"status": "started"}
    await in_background(services)


async def test_a_download_cancelled_before_it_starts_gives_up_its_turn(
    services: Services, wiki: FakeWiki
) -> None:
    await full_buckets(services, BucketRequest())
    assert services.sync.is_running is True
    (task,) = services._background
    task.cancel()
    await asyncio.wait([task])
    await asyncio.sleep(0)
    assert wiki.queries == []
    assert services.sync.is_running is False


async def test_a_download_that_crashes_is_logged_and_gives_up_its_turn(
    services: Services, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def crash(self: BucketClient, bucket: str) -> list[Row]:
        raise KeyError("something nobody thought of")

    monkeypatch.setattr(BucketClient, "fetch_all", crash)
    await full_buckets(services, BucketRequest())
    (task,) = services._background
    await asyncio.wait([task])
    await asyncio.sleep(0)
    assert "Background work failed" in caplog.text
    assert "something nobody thought of" in caplog.text
    assert services._background == set()
    assert services.sync.is_running is False


# ------------------------------------------------------------- names that differ only in case


def contents(knowledge: Database) -> dict[str, Counter[tuple[Any, ...]]]:
    """Every row of every catalogue and of the search index, whatever its id."""
    tables = [spec.table for spec in BUCKET_TABLES.values()]
    found = {}
    with knowledge.read() as conn:
        for table in [*tables, "entities"]:
            rows = conn.execute(f"SELECT * FROM {table}").fetchall()
            found[table] = Counter(tuple(row)[1:] for row in rows)
    return found


def page_rows(page: str, name: str) -> dict[str, list[Row]]:
    """An item with something in each bucket that an item fetch reads."""
    return {
        "infobox_item": [item(page, name=name)],
        "recipe": [{"page_name": page, "production_output": [name]}],
        "disassembly": [{"page_name": page, "name": name, "normal_materials": ["Simple parts"]}],
        "storeline": [{"page_name": f"{page} shop", "sold_item": name}],
        "dropsline": [{"page_name": f"{page} boss", "item_name": name}],
    }


@pytest.mark.parametrize("new_name", ["NOVA", "Nova cannon"])
async def test_a_fetch_leaves_a_page_named_almost_the_same_alone(
    knowledge: Database, wiki: FakeWiki, clock: FakeClock, tmp_path: Path, new_name: str
) -> None:
    held, new = page_rows("Nova", "Nova"), page_rows("NOVA", new_name)
    wiki.buckets |= held
    sync = sync_with(knowledge, wiki, clock)
    await sync.sync_buckets(BUCKET_TABLES)
    wiki.buckets |= {bucket: [*held[bucket], *new[bucket]] for bucket in held}

    for _ in range(2):  # doing it again adds nothing either
        await sync.fetch_item(new_name)
        after = contents(knowledge)
        assert after["items"].total() == after["recipes"].total() == 2
        assert after["store_lines"].total() == after["drops"].total() == 2

    # Exactly what downloading everything again would have given.
    fresh = open_knowledge(tmp_path / "fresh" / "knowledge.db")
    await sync_with(fresh, wiki, clock).sync_buckets(BUCKET_TABLES)
    expected = contents(fresh)
    fresh.close()
    assert after == expected


async def test_a_page_may_be_asked_for_by_its_own_name(
    knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    """Even one that is newer than a complete catalogue, and all of its variants come along."""
    sync = sync_with(knowledge, wiki, clock)
    await sync.sync_buckets(BUCKET_TABLES)
    potions = [f"Super restore ({doses})" for doses in (3, 4)]
    wiki.buckets["infobox_item"] = [
        {**item("Super restore", name=name), "version_anchor": name} for name in potions
    ]
    wiki.buckets["storeline"] = [{"page_name": "Shop", "sold_item": name} for name in potions]
    stored = await sync.fetch_item("super restore")
    assert stored == {"infobox_item": 2, "storeline": 2}


# ----------------------------------------------------- a sync and what is read during it


class PausedSync:
    """A sync that waits before it asks what has changed, and again once it has published."""

    def __init__(self, sync: WikiSync, monkeypatch: pytest.MonkeyPatch) -> None:
        self.sync = sync
        self.has_begun, self.go_on = asyncio.Event(), asyncio.Event()
        self.has_published, self.end = asyncio.Event(), threading.Event()
        loop, changes, record = (
            asyncio.get_running_loop(),
            sync._recent_changes,
            sync._record_status,
        )

        async def paused_changes(*args: Any) -> Any:
            self.has_begun.set()
            await self.go_on.wait()
            return await changes(*args)

        def paused_record(*args: Any) -> None:
            loop.call_soon_threadsafe(self.has_published.set)
            assert self.end.wait(10)
            record(*args)

        monkeypatch.setattr(sync, "_recent_changes", paused_changes)
        monkeypatch.setattr(sync, "_record_status", paused_record)


@pytest.mark.parametrize("asked_for", ["Bank", "Alias"])
@pytest.mark.parametrize("name", ["articles", "places"])
async def test_what_was_asked_for_before_a_sync_let_go_of_it_is_not_kept(
    sync: WikiSync,
    wiki: FakeWiki,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    asked_for: str,
) -> None:
    """Even though that sync had begun already: a server that is behind can have answered, and by
    then the later revision is gone that it would be compared with."""
    cache = getattr(sync, name)
    await sync.run_incremental()
    clock.advance(hours=1)
    if asked_for == "Alias":  # or it would be read from what is saved
        wiki.render("Bank", "<p>New.</p>", 2)
        await cache.read("Bank")
    wiki.change(1, "Bank")

    fetch, has_answer, hand_over = cache._fetch, asyncio.Event(), asyncio.Event()

    async def slowly(*asked: Any) -> Any:
        page = await fetch(*asked)
        has_answer.set()
        await hand_over.wait()
        return page

    pausing = PausedSync(sync, monkeypatch)
    running = asyncio.create_task(sync.run_incremental())
    await asyncio.wait_for(pausing.has_begun.wait(), 5)
    wiki.render("Bank", "<p>Old.</p>", 1)
    wiki.rendered["Alias"] = wiki.rendered["Bank"]
    monkeypatch.setattr(cache, "_fetch", slowly)
    reading = asyncio.create_task(cache.read(asked_for))
    await asyncio.wait_for(has_answer.wait(), 5)
    pausing.go_on.set()
    await asyncio.wait_for(pausing.has_published.wait(), 5)
    try:
        hand_over.set()
        old, from_cache = await reading
        assert (old.page.revid, from_cache) == (1, False)  # it can be read all the same
        assert cache.load("Bank") is None
        assert cache.load("Alias") is None
        # Whoever asks from now on is told what is true by now, and that is kept.
        wiki.render("Bank", "<p>New.</p>", 2)
        assert (await cache.read("Bank"))[0].page.revid == 2
    finally:
        pausing.end.set()
    assert (await running).changes_seen == 1
    new, from_cache = await cache.read("Bank")
    assert (new.page.revid, from_cache) == (2, True)
