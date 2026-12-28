"""Checking the wiki unasked: when it happens, and above all when it doesn't."""

import asyncio
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from rs3_workbench.config import Settings
from rs3_workbench.db.connection import Database
from rs3_workbench.sync.incremental import WikiSync
from rs3_workbench.sync.scheduler import AutoSync
from rs3_workbench.sync.seed import seed_golden
from tests.fakes import Client, FakeClock, FakeUpstream, FakeWiki, HeldWiki, sync_with


@pytest.fixture
def auto(sync: WikiSync, clock: FakeClock) -> AutoSync:
    return AutoSync(sync, 24, clock)


# ------------------------------------------------------------------------ when it is due


async def test_nothing_happens_before_the_first_sync(
    auto: AutoSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    await auto.check()
    seed_golden(knowledge, clock=clock)  # the sample comes from a file, not from the wiki
    clock.advance(days=3)
    await auto.check()
    assert auto.next_at() is None
    assert wiki.queries == []


async def test_it_runs_when_due_and_not_before(
    auto: AutoSync, sync: WikiSync, wiki: FakeWiki, clock: FakeClock
) -> None:
    await sync.run_incremental()
    wiki.queries.clear()
    clock.advance(hours=23, minutes=59)
    await auto.check()
    assert wiki.queries == []

    clock.advance(minutes=1)
    wiki.change(1, "Some page")
    await auto.check()
    _, report = sync.history()
    assert report
    assert (report.status, report.mode, report.changes_seen) == ("ok", "incremental", 1)
    assert auto.next_at() == clock() + timedelta(hours=24)


async def test_a_restart_doesnt_bring_the_next_check_forward(
    auto: AutoSync, sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    await sync.run_incremental()
    due = auto.next_at()
    wiki.queries.clear()
    for _ in range(5):
        clock.advance(hours=4)
        restarted = AutoSync(sync_with(knowledge, wiki, clock), 24, clock)
        await restarted.check()
        assert restarted.next_at() == due
    assert wiki.queries == []


async def test_a_sync_by_hand_puts_it_off(
    auto: AutoSync, sync: WikiSync, wiki: FakeWiki, clock: FakeClock
) -> None:
    wiki.buckets["infobox_item"] = []
    await sync.run_incremental()
    clock.advance(hours=20)
    await sync.sync_buckets(["infobox_item"])
    wiki.queries.clear()
    clock.advance(hours=20)
    await auto.check()
    assert wiki.queries == []


async def test_it_stays_out_of_the_way_of_a_running_sync(
    sync: WikiSync, knowledge: Database, clock: FakeClock
) -> None:
    await sync.run_incremental()
    clock.advance(hours=25)
    held = HeldWiki(clock)
    busy = sync_with(knowledge, held, clock)
    by_hand = asyncio.create_task(busy.run_incremental())
    await held.asked.wait()

    auto = AutoSync(busy, 24, clock)
    await asyncio.wait_for(auto.check(), 5)
    assert held.queries == []  # still only the request being held

    held.release.set()
    assert (await by_hand).status == "ok"
    assert held.count("siteinfo") == 1


# ----------------------------------------------------------------------- when it goes wrong


async def test_a_failure_is_recorded_and_retried_after_an_hour(
    auto: AutoSync, sync: WikiSync, wiki: FakeWiki, clock: FakeClock
) -> None:
    await sync.run_incremental()
    watermark, _ = sync.history()
    clock.advance(hours=24)
    wiki.fail_when = "siteinfo"
    await auto.check()
    kept, report = sync.history()
    assert report
    assert (report.status, kept) == ("failed", watermark)

    wiki.fail_when = None
    wiki.queries.clear()
    clock.advance(minutes=59)
    await auto.check()
    assert wiki.queries == []
    clock.advance(minutes=1)
    await auto.check()
    assert sync.history()[1].status == "ok"  # type: ignore[union-attr]


async def test_a_crash_doesnt_end_it_or_make_it_spin(
    auto: AutoSync,
    sync: WikiSync,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await sync.run_incremental()
    clock.advance(hours=24)
    attempts = []

    async def crash() -> None:
        attempts.append(clock())
        raise KeyError("something nobody thought of")

    with monkeypatch.context() as broken:
        broken.setattr(sync, "run_incremental", crash)
        for _ in range(61):  # leaves no report, so nothing on record says to wait
            await auto.check()
            clock.advance(minutes=1)
    assert len(attempts) == 2
    assert "crashed" in caplog.text

    clock.advance(hours=1)
    await auto.check()
    assert auto.next_at() == clock() + timedelta(hours=24)


async def test_the_loop_keeps_looking(sync: WikiSync, wiki: FakeWiki, clock: FakeClock) -> None:
    """Including for a first sync that only happens once it is already going."""
    looks = 0

    async def sleep(seconds: float) -> None:
        nonlocal looks
        looks += 1
        clock.advance(seconds=seconds)
        if looks == 3:
            assert wiki.queries == []
            await sync.run_incremental()
        if looks == 3 + 2 * 60 + 1:  # one more than two hours of looking once a minute
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await AutoSync(sync, 1, clock, sleep=sleep).run()
    assert wiki.count("siteinfo") == 3


async def test_cancelling_a_check_leaves_everything_as_it_was(
    sync: WikiSync, knowledge: Database, clock: FakeClock
) -> None:
    await sync.run_incremental()
    before = sync.history()
    clock.advance(hours=25)
    held = HeldWiki(clock)
    interrupted = sync_with(knowledge, held, clock)
    running = asyncio.create_task(AutoSync(interrupted, 24, clock).run())
    await held.asked.wait()
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert interrupted.is_running is False
    assert interrupted.history() == before


# ---------------------------------------------------------------------------- in the app


@pytest.mark.parametrize("hours", [-1, "nan", "inf", 24 * 30])
def test_senseless_intervals_are_refused(
    make_settings: Callable[..., Settings], hours: Any
) -> None:
    with pytest.raises(ValidationError, match="auto_sync_hours"):
        make_settings(auto_sync_hours=hours)


def background(client: Client) -> set[asyncio.Task[Any]]:
    return client.http.app.state.services._background  # type: ignore[attr-defined]


def test_it_is_off_unless_asked_for(
    boot: Callable[..., Client], upstream: FakeUpstream, wiki: FakeWiki, clock: FakeClock
) -> None:
    upstream.handlers["runescape.wiki"] = wiki.answer
    client = boot()
    client.post("/sync/incremental")
    clock.advance(days=2)
    wiki.queries.clear()
    client = boot()
    status = client.get("/sync/status")
    assert (status["auto_sync_hours"], status["next_auto_sync_at"]) == (0, None)
    assert background(client) == set()
    assert wiki.queries == []


def test_it_starts_and_stops_with_the_app(
    boot: Callable[..., Client], upstream: FakeUpstream, wiki: FakeWiki, clock: FakeClock
) -> None:
    upstream.handlers["runescape.wiki"] = wiki.answer
    client = boot(auto_sync_hours=24)
    status = client.get("/sync/status")
    assert (status["auto_sync_hours"], status["next_auto_sync_at"]) == (24, None)
    client.post("/sync/incremental")
    assert client.get("/sync/status")["next_auto_sync_at"] == "2026-12-24T10:15:00Z"
    (task,) = background(client)

    clock.advance(hours=30)
    wiki.queries.clear()
    client = boot(auto_sync_hours=24)  # stops the first one
    assert task.cancelled()
    deadline = time.monotonic() + 10
    while client.get("/sync/status")["next_auto_sync_at"] != "2026-12-25T16:15:00Z":
        assert time.monotonic() < deadline, "the overdue check never ran"
        time.sleep(0.01)
    assert wiki.count("recentchanges") == 1
