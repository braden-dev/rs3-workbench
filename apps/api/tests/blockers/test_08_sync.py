"""P1: only complete, consistent answers from the wiki are published."""

from typing import Any

import httpx
import pytest

from rs3_workbench.adapters.wiki_bucket import BUCKETS, BucketClient
from rs3_workbench.adapters.wiki_http import PoliteClient
from rs3_workbench.adapters.wiki_pages import WikiPages
from rs3_workbench.clock import iso
from rs3_workbench.db.connection import Database
from rs3_workbench.db.guides import load_guide
from rs3_workbench.errors import UpstreamError
from rs3_workbench.sync.incremental import WikiSync
from tests.fakes import START, FakeClock, FakeWiki, hold_guides

QUEST = "Chef's Assistant"
GUIDE = f"{QUEST}/Quick guide"


def client_for(transport: httpx.AsyncBaseTransport) -> PoliteClient:
    return PoliteClient(user_agent="tests", min_interval_s=0, max_retries=0, transport=transport)


def items(*rows: tuple[str, str]) -> list[dict[str, Any]]:
    return [
        {"page_name": page, "item_name": name, "item_id": [i]}
        for i, (page, name) in enumerate(rows)
    ]


def held_items(knowledge: Database) -> list[str]:
    with knowledge.read() as conn:
        rows = conn.execute("SELECT item_name FROM items ORDER BY item_name")
        return [row["item_name"] for row in rows]


# ------------------------------------------------------------------- bucket pages


class Pages(httpx.AsyncBaseTransport):
    """A bucket that answers with prepared pages, repeating the last one for ever."""

    def __init__(self, *pages: Any) -> None:
        self.pages = list(pages)
        self.requests = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if "curtimestamp" in request.url.params:
            return httpx.Response(200, json={"curtimestamp": iso(START)})
        self.requests += 1
        assert self.requests < 50, "the paging never ends"
        page = self.pages.pop(0) if len(self.pages) > 1 else self.pages[0]
        return httpx.Response(200, json=page)


def bucket(*names: str) -> dict[str, Any]:
    return {"bucket": items(*((name, name) for name in names))}


def variants(*names: str) -> dict[str, Any]:
    """Item rows named after the page they are on and which variant they are: A1, B1, B2."""
    return {
        "bucket": [
            {"page_name": n[0], "item_name": n[0], "version_anchor": n[1:], "item_id": [ord(n[-1])]}
            for n in names
        ]
    }


async def publish(
    knowledge: Database, clock: FakeClock, pages: list[Any], page_size: int, name: str
) -> str:
    client = client_for(Pages(*pages))
    buckets = BucketClient(client, page_size=page_size)
    return (
        await WikiSync(knowledge, client, buckets, WikiPages(client), clock).sync_buckets([name])
    ).status


@pytest.mark.parametrize(
    ("page_size", "pages"),
    [
        # B2 was there a moment ago.
        (3, [variants("A1", "B1", "B2"), variants("B1")]),
        (3, [variants("A1", "B1", "B2"), variants("B2")]),
        (3, [variants("A1", "B1", "B2"), variants("B1", "C1", "D1"), variants("D1")]),
        (3, [variants("A1", "B1", "B2"), variants("B1", "B3")]),  # and B3 doesn't make up for it
        # One wiki page fills the whole answer, so more is asked for.
        (2, [variants("A1", "A2"), variants("A1", "B1")]),
        (2, [variants("A1", "B1"), variants("B2", "B3"), variants("B1", "B2", "C1")]),
        (2, [variants("A1", "B1"), variants("B2", "B3"), variants("B2", "B3", "C1")]),
        # The same row twice: on a short page, inside a full one, and at a boundary.
        (9, [variants("A1", "B1", "B1")]),
        (4, [variants("A1", "A1", "B1", "C1"), variants("C1")]),
        (3, [variants("A1", "B1", "B1"), variants("B1", "B1", "C1")]),
        (3, [variants("A1", "B1", "B1"), variants("B1", "B1")]),
    ],
)
async def test_lost_and_repeated_rows_are_refused(
    knowledge: Database, clock: FakeClock, page_size: int, pages: list[Any]
) -> None:
    assert await publish(knowledge, clock, [bucket("Old")], 9, "infobox_item") == "ok"
    assert await publish(knowledge, clock, pages, page_size, "infobox_item") == "failed"
    assert held_items(knowledge) == ["Old"]


async def test_the_rest_of_a_cut_off_page_may_come_in_any_order(
    knowledge: Database, clock: FakeClock
) -> None:
    pages = [
        variants("A1", "B1", "B2"),
        variants("B3", "B2", "B1"),
        variants("B1", "B3", "B2", "C1"),
    ]
    assert await publish(knowledge, clock, pages, 3, "infobox_item") == "ok"
    assert held_items(knowledge) == ["A", "B", "B", "B", "C"]


async def test_two_versions_of_one_variant_are_refused(
    knowledge: Database, clock: FakeClock
) -> None:
    assert await publish(knowledge, clock, [bucket("Old")], 9, "infobox_item") == "ok"
    page = variants("A1", "A1")
    page["bucket"][1]["item_id"] = [7]
    assert await publish(knowledge, clock, [page], 9, "infobox_item") == "failed"
    assert held_items(knowledge) == ["Old"]
    # Where the wiki does give them different names, they are different variants.
    for number, row in enumerate(page["bucket"]):
        row |= {"page_name_sub": f"A#{number}", "item_id": [7]}
    assert await publish(knowledge, clock, [page], 9, "infobox_item") == "ok"
    assert held_items(knowledge) == ["A", "A"]


async def test_a_line_the_wiki_lists_twice_counts_once(
    knowledge: Database, clock: FakeClock
) -> None:
    """Real for a few hundred shop lines, so refusing it would end every sync of the shops."""
    line = {"page_name": "Ticket Exchange", "sold_item": "Clean toadflax", "store_sell_price": "1"}
    dearer = {**line, "store_sell_price": "5"}
    pages = [{"bucket": [line, dearer, line]}]
    assert await publish(knowledge, clock, pages, 9, "storeline") == "ok"
    with knowledge.read() as conn:
        prices = [r["store_sell_price"] for r in conn.execute("SELECT * FROM store_lines")]
    assert sorted(prices) == ["1", "5"]
    # Which doesn't excuse losing one between two answers.
    pages = [{"bucket": [line, line]}, {"bucket": [line]}]
    assert await publish(knowledge, clock, pages, 2, "storeline") == "failed"


@pytest.mark.parametrize(
    "pages",
    [
        [bucket("A", "B")],  # the same full page, over and over
        [bucket("A", "B", "C"), bucket("A", "B", "C")],
        [bucket("A", "B"), bucket("C", "D")],  # B was cut off and never came back
        [bucket("A", "B"), bucket("B", "A")],  # an earlier page again
        [bucket("A", "B"), bucket()],  # ran out before the page it promised
        [bucket("A", "B"), {}],
        [bucket("A", "B"), {"bucket": None}],
        [bucket("A", "B"), {"bucket": {"0": {"page_name": "B"}}}],
        [bucket("A", "B"), {"bucket": ["B"]}],
        [bucket("A", "B"), {"bucket": [{"item_name": "B"}]}],
        [bucket("A", "B"), {"error": "timed out"}],
        [{"warnings": "something else entirely"}],
    ],
)
async def test_repeated_or_malformed_pages_are_refused(
    knowledge: Database, clock: FakeClock, pages: list[Any]
) -> None:
    good = client_for(Pages(bucket("Old")))
    sync = WikiSync(knowledge, good, BucketClient(good, page_size=2), WikiPages(good), clock)
    seeded = await sync.sync_buckets(["infobox_item"])
    assert (seeded.status, seeded.error) == ("ok", None)

    bad = client_for(Pages(*pages))
    sync = WikiSync(knowledge, bad, BucketClient(bad, page_size=2), WikiPages(bad), clock)
    report = await sync.sync_buckets(["infobox_item"])
    assert report.status == "failed"
    assert held_items(knowledge) == ["Old"]  # exactly as it was


@pytest.mark.parametrize("page_size", [1, 2, 3, 4, 7, 100])
async def test_ties_at_a_page_boundary_lose_and_repeat_nothing(
    wiki: FakeWiki, page_size: int
) -> None:
    rows = items(*(("Potion", f"Potion ({n})") for n in range(5)), ("Axe", "Axe"), ("Zed", "Zed"))
    wiki.buckets["infobox_item"] = rows
    shuffles = iter(range(1000))

    genuine = wiki._bucket

    def unstable(query: str) -> dict[str, Any]:
        """Tied rows come back in a different order for every request."""
        turn = next(shuffles) % len(rows)
        wiki.buckets["infobox_item"] = rows[turn:] + rows[:turn]
        return genuine(query)

    wiki._bucket = unstable  # type: ignore[method-assign]
    found = await BucketClient(client_for(wiki), page_size=page_size).fetch_all("infobox_item")
    assert sorted(r["item_name"] for r in found) == sorted(r["item_name"] for r in rows)


# ------------------------------------------------------------------- deletions


async def test_a_page_the_answer_left_out_is_not_a_deletion(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    hold_guides(knowledge, wiki, clock)
    await sync.run_incremental()
    clock.advance(hours=1)
    wiki.change(5, GUIDE)
    genuine = wiki._revisions
    omissions = (
        lambda pages: [p for p in pages if p.get("title") != GUIDE],
        lambda pages: [{k: v for k, v in p.items() if k != "revisions"} for p in pages],
        lambda _: [],
    )
    for omit in omissions:

        def answer(query: dict[str, str], omit: Any = omit) -> dict[str, Any]:
            payload = genuine(query)
            payload["query"]["pages"] = omit(payload["query"]["pages"])
            return payload

        wiki._revisions = answer  # type: ignore[method-assign]
        report = await sync.run_incremental()
        assert (report.status, report.removed) == ("failed", [])
        with knowledge.read() as conn:
            assert load_guide(conn, QUEST) is not None

    # The change is still pending, and an explicit "missing" is believed.
    wiki._revisions = genuine  # type: ignore[method-assign]
    del wiki.pages[GUIDE], wiki.ids[GUIDE]
    assert (await sync.run_incremental()).removed == [QUEST]


async def test_malformed_change_lists_fail_the_sync(
    sync: WikiSync, wiki: FakeWiki, clock: FakeClock
) -> None:
    await sync.run_incremental()
    clock.advance(hours=1)
    for payload in ({}, {"query": {}}, {"query": {"recentchanges": None}}, {"batchcomplete": True}):
        wiki._recent_changes = lambda _query, p=payload: p  # type: ignore[method-assign]
        assert (await sync.run_incremental()).status == "failed"


async def test_revision_lookups_need_an_explicit_missing() -> None:
    gone = {"query": {"pages": [{"title": "A", "missing": True}]}}
    pages = WikiPages(client_for(Pages(gone)))
    assert await pages.fetch_revids(["A"]) == {"A": None}
    with pytest.raises(UpstreamError, match="left out"):
        await pages.fetch_revids(["A", "B"])


# ------------------------------------------------------------------- moves


@pytest.fixture
def every_bucket(wiki: FakeWiki) -> None:
    wiki.buckets = {name: [] for name in BUCKETS}


@pytest.mark.usefixtures("every_bucket")
async def test_a_moved_guide_is_followed_without_a_redirect(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    hold_guides(knowledge, wiki, clock)
    await sync.run_incremental()
    clock.advance(hours=1)
    text = "==A==\n{{Checklist|\n* Talk to the cook.\n}}"
    wiki.move(7, QUEST, "Cook's Assistant")
    wiki.move(8, GUIDE, "Cook's Assistant/Quick guide")
    wiki.pages["Cook's Assistant/Quick guide"] = (999_999_999, text)
    report = await sync.run_incremental()
    assert (report.status, report.error) == ("ok", None)
    with knowledge.read() as conn:
        found = load_guide(conn, "Cook's Assistant")
    assert found
    assert [step.title for step in found[0].steps] == ["Talk to the cook."]
    # Asked for by id, not by hoping that the old title leads somewhere.
    assert wiki.count("pageids") >= 1


@pytest.mark.usefixtures("every_bucket")
@pytest.mark.parametrize("coverage", ["full", "partial"])
async def test_bucket_rows_follow_a_moved_page(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock, coverage: str
) -> None:
    wiki.buckets["infobox_item"] = items(("Old name", "Old name"), ("Bystander", "Bystander"))
    if coverage == "full":
        await sync.sync_buckets(["infobox_item"])
    else:
        await sync.fetch_item("Old name")
        assert sync.status().buckets["infobox_item"].coverage == "partial"
        assert held_items(knowledge) == ["Old name"]
    await sync.run_incremental()
    clock.advance(hours=1)
    wiki.id_of("Old name")
    wiki.move(9, "Old name", "New name")
    wiki.buckets["infobox_item"] = items(("New name", "New name"), ("Bystander", "Bystander"))

    assert (await sync.run_incremental()).status == "ok"
    kept = ["Bystander"] if coverage == "full" else []
    assert held_items(knowledge) == [*kept, "New name"]


@pytest.mark.usefixtures("every_bucket")
async def test_a_move_is_followed_to_where_the_page_is_now(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    """Moved twice, with a different page created at the first stop since."""
    wiki.buckets["infobox_item"] = items(("First", "Thing"))
    await sync.fetch_item("First")
    await sync.run_incremental()
    clock.advance(hours=1)
    wiki.id_of("First")
    wiki.move(1, "First", "Second")
    wiki.move(2, "Second", "Third")
    wiki.id_of("Second")
    wiki.buckets["infobox_item"] = items(("Third", "Thing"), ("Second", "Impostor"))
    assert (await sync.run_incremental()).status == "ok"
    assert held_items(knowledge) == ["Thing"]
