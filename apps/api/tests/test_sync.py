"""Gate 4: staying fresh from ``recentchanges``, and surviving a broken upstream."""

from datetime import timedelta
from typing import Any

import httpx
import pytest

from rs3_workbench.adapters.wiki_bucket import BucketClient
from rs3_workbench.adapters.wiki_http import PoliteClient
from rs3_workbench.adapters.wiki_pages import WikiPages
from rs3_workbench.clock import iso
from rs3_workbench.db.connection import Database
from rs3_workbench.db.guides import load_guide
from rs3_workbench.db.knowledge import get_state
from rs3_workbench.errors import UpstreamError
from rs3_workbench.sync.incremental import OVERLAP, WATERMARK, WikiSync
from rs3_workbench.sync.seed import seed_golden
from tests.fakes import FakeClock, FakeWiki, hold_guides

GUIDE = "Chef's Assistant"
GUIDE_TEXT = "==Start==\n{{Checklist|\n* Talk to the [[Head chef]].\n* A brand new step.\n}}"


def watermark(knowledge: Database) -> Any:
    with knowledge.read() as conn:
        return get_state(conn, WATERMARK)


def guide_steps(knowledge: Database, quest: str = GUIDE) -> list[str]:
    with knowledge.read() as conn:
        found = load_guide(conn, quest)
    assert found
    return [step.title for step in found[0].steps]


async def test_first_sync_sets_a_watermark_without_downloading(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    hold_guides(knowledge, wiki, clock)
    report = await sync.run_incremental()
    assert (report.status, report.mode) == ("ok", "initialised")
    assert report.guides_refreshed == []
    assert watermark(knowledge)["last_rc_timestamp"] == iso(clock())


async def test_only_changed_guides_are_refetched(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    hold_guides(knowledge, wiki, clock)
    await sync.run_incremental()
    clock.advance(hours=1)
    wiki.change(5, f"{GUIDE}/Quick guide")
    wiki.change(6, "Some unrelated page")
    wiki.pages[f"{GUIDE}/Quick guide"] = (999_999_999, GUIDE_TEXT)

    report = await sync.run_incremental()

    assert report.guides_refreshed == [GUIDE]
    assert report.changes_seen == 2
    assert guide_steps(knowledge) == ["Talk to the Head chef.", "A brand new step."]
    assert watermark(knowledge)["last_rc_id"] == 6


async def test_changes_are_followed_through_every_continue_token(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    await sync.run_incremental()
    clock.advance(hours=1)
    wiki.page_size = 3
    for rcid in range(1, 11):
        wiki.change(rcid, f"Page {rcid}", minutes_ago=30 - rcid)
    report = await sync.run_incremental()
    assert report.changes_seen == 10
    assert wiki.count("rccontinue") == 3


async def test_overlap_is_requeried_but_deduplicated(
    sync: WikiSync, wiki: FakeWiki, clock: FakeClock
) -> None:
    await sync.run_incremental()
    clock.advance(minutes=30)
    wiki.change(1, "Page 1", minutes_ago=2)
    assert (await sync.run_incremental()).changes_seen == 1

    clock.advance(minutes=5)
    # Written late with an earlier timestamp: only the overlap window can catch it.
    wiki.change(2, "Page 2", minutes_ago=9)
    report = await sync.run_incremental()
    assert report.changes_seen == 1
    last = [q for q in wiki.queries if q.get("list") == "recentchanges"][-1]
    assert last["rcend"] == iso(clock() - timedelta(minutes=7) - OVERLAP)


async def test_failure_leaves_data_and_watermark_alone(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    hold_guides(knowledge, wiki, clock)
    await sync.run_incremental()
    before, steps = watermark(knowledge), guide_steps(knowledge)
    clock.advance(hours=1)
    wiki.page_size = 1
    wiki.change(5, f"{GUIDE}/Quick guide", minutes_ago=5)
    wiki.change(6, "Another page", minutes_ago=4)
    wiki.pages[f"{GUIDE}/Quick guide"] = (999_999_999, GUIDE_TEXT)

    for breaking_point in ("rccontinue", "titles"):
        wiki.fail_when = breaking_point
        report = await sync.run_incremental()
        assert report.status == "failed"
        assert "500" in (report.error or "")
        assert watermark(knowledge) == before
        assert guide_steps(knowledge) == steps

    # The same window is replayed in full once the wiki is back.
    wiki.fail_when = None
    assert (await sync.run_incremental()).guides_refreshed == [GUIDE]


async def test_long_absence_verifies_everything_held(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    hold_guides(knowledge, wiki, clock)
    await sync.run_incremental()
    wiki.queries.clear()
    clock.advance(days=45)
    wiki.pages[f"{GUIDE}/Quick guide"] = (999_999_999, GUIDE_TEXT)
    report = await sync.run_incremental()
    assert report.mode == "full_verification"
    assert GUIDE in report.guides_refreshed
    assert wiki.count("recentchanges") == 0


async def test_deleted_pages(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    hold_guides(knowledge, wiki, clock)
    await sync.run_incremental()
    clock.advance(hours=1)
    wiki.change(7, f"{GUIDE}/Quick guide", type="log", logtype="delete")
    del wiki.pages[f"{GUIDE}/Quick guide"], wiki.ids[f"{GUIDE}/Quick guide"]
    report = await sync.run_incremental()
    assert report.removed == [GUIDE]
    with knowledge.read() as conn:
        assert load_guide(conn, GUIDE) is None


async def test_an_unreadable_new_revision_does_not_replace_a_good_guide(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    hold_guides(knowledge, wiki, clock)
    await sync.run_incremental()
    steps = guide_steps(knowledge)
    clock.advance(hours=1)
    wiki.change(8, f"{GUIDE}/Quick guide")
    wiki.pages[f"{GUIDE}/Quick guide"] = (999_999_999, "Layout nobody has seen before")
    report = await sync.run_incremental()
    assert report.warnings
    assert guide_steps(knowledge) == steps


def _items(*names: str) -> list[dict[str, Any]]:
    return [{"page_name": n, "item_name": n, "item_id": [i]} for i, n in enumerate(names)]


def _names(knowledge: Database) -> set[str]:
    with knowledge.read() as conn:
        return {row["item_name"] for row in conn.execute("SELECT item_name FROM items")}


async def test_bucket_errors_inside_http_200_are_errors(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    seed_golden(knowledge, clock=clock)
    before = _names(knowledge)
    report = await sync.sync_buckets(["infobox_item"])  # the fake wiki has no such bucket
    assert report.status == "failed"
    assert "does not exist" in (report.error or "")
    assert _names(knowledge) == before

    client = PoliteClient(user_agent="tests", min_interval_s=0, max_retries=0, transport=wiki)
    with pytest.raises(UpstreamError, match="does not exist"):
        await BucketClient(client).fetch_all("infobox_item")


async def test_buckets_are_published_whole_or_not_at_all(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki
) -> None:
    wiki.buckets["infobox_item"] = _items("A", "B", "C", "D", "E")
    wiki.fail_when = "'>=','D'"
    assert (await sync.sync_buckets(["infobox_item"])).status == "failed"
    assert _names(knowledge) == set()

    wiki.fail_when = None
    report = await sync.sync_buckets(["infobox_item"])
    assert report.bucket_rows == {"infobox_item": 5}
    assert _names(knowledge) == {"A", "B", "C", "D", "E"}
    assert sync.status().buckets["infobox_item"].coverage == "full"


async def test_synced_buckets_follow_page_changes(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    wiki.buckets["infobox_item"] = _items("A", "B")
    await sync.sync_buckets(["infobox_item"])
    clock.advance(hours=1)
    wiki.buckets["infobox_item"] = _items("B", "Brand new")
    wiki.change(1, "A")
    wiki.change(2, "Brand new")
    report = await sync.run_incremental()
    assert report.status == "ok"
    assert _names(knowledge) == {"B", "Brand new"}


async def test_revision_checks_are_batched_by_fifty(wiki: FakeWiki) -> None:
    client = PoliteClient(user_agent="tests", min_interval_s=0, max_retries=0, transport=wiki)
    titles = [f"Page {n}" for n in range(120)]
    wiki.pages = {title: (n, "") for n, title in enumerate(titles)}
    revids = await WikiPages(client).fetch_revids(titles)
    assert len(wiki.queries) == 3
    assert revids["Page 119"] == 119


async def test_client_paces_and_honours_retry_after() -> None:
    answers = iter([httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(200, json=1)])
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    client = PoliteClient(
        user_agent="tests",
        min_interval_s=1,
        max_retries=1,
        transport=httpx.MockTransport(lambda _: next(answers)),
        sleep=sleep,
    )
    assert await client.get_json("https://example.org/x") == 1
    assert 7 in slept
    assert any(0 < seconds <= 1 for seconds in slept)


async def test_older_guide_parser_is_refreshed_without_an_edit(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    hold_guides(knowledge, wiki, clock)
    await sync.run_incremental()
    with knowledge.write() as conn:
        conn.execute("UPDATE quest_quick_guides SET parser_version=1 WHERE quest_page=?", (GUIDE,))
        assert load_guide(conn, GUIDE)[0].parser_version == 1
    title = f"{GUIDE}/Quick guide"
    wiki.pages[title] = (
        wiki.pages[title][0],
        GUIDE_TEXT.replace("step.", "step. [[File:Map.png]]"),
    )
    clock.advance(hours=1)
    assert (await sync.run_incremental()).guides_refreshed == [GUIDE]
    with knowledge.read() as conn:
        guide, _ = load_guide(conn, GUIDE)
        assert guide.parser_version == 2
        assert guide.steps[-1].detail["images"][0]["file"] == "Map.png"
