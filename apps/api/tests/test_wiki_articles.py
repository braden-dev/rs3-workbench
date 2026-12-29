"""Reading articles in the app: where they come from, and when a saved copy is let go."""

import asyncio
import contextlib
import threading
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from rs3_workbench.adapters import wiki_pages
from rs3_workbench.adapters.wiki_pages import RenderedPage
from rs3_workbench.db import articles
from rs3_workbench.db.connection import Database
from rs3_workbench.db.saved import Saved
from rs3_workbench.errors import InvalidStateError, NotFoundError, UpstreamError
from rs3_workbench.sync.incremental import WikiSync
from rs3_workbench.sync.page_cache import Read
from tests.fakes import Client, FakeClock, FakeUpstream, FakeWiki, HeldWiki, sync_with

WIKI = "runescape.wiki"


@pytest.fixture
def reader(client: Client, upstream: FakeUpstream, wiki: FakeWiki) -> Client:
    upstream.handlers[WIKI] = wiki.answer
    return client


def saved(knowledge: Database) -> list[str]:
    with knowledge.read() as conn:
        rows = conn.execute("SELECT page_name FROM wiki_articles ORDER BY page_name")
        return [row[0] for row in rows]


async def read(sync: WikiSync, title: str = "Bank") -> tuple[str, bool]:
    article = await sync.read_article(title)
    return article.html, article.from_cache


# ---------------------------------------------------------------------------------- the API


def test_an_article(reader: Client, wiki: FakeWiki) -> None:
    wiki.render(
        "Plague's End",
        '<h2 id="A_&amp;_B">A &amp; B</h2><script>alert(1)</script><a href="/w/Bank">Bank</a>',
        revid=42,
        displaytitle="<i>Plague's</i> End",
        sections=[
            {"index": "T-1", "level": "2", "line": "A &amp; <i>B</i>", "anchor": "A_&_B"}
        ],
    )  # fmt: skip
    first = reader.get("/wiki/page", title="https://runescape.wiki/w/Plague%27s_End")
    again = reader.get("/wiki/page", title="plague's_End")

    assert (first.pop("from_cache"), again.pop("from_cache")) == (False, True)
    assert first == again
    assert "<script" not in first["html"]
    assert 'data-wiki-page="Bank"' in first["html"]
    assert 'id="wiki-sec-A_&amp;_B"' in first.pop("html")
    assert first == {
        "maps": [],
        "map_version": "2026-12-14",
        "title": "Plague's End",
        "page": "Plague's End",
        "revid": 42,
        "url": "https://runescape.wiki/w/Plague's_End",
        "sections": [{"index": "T-1", "level": 2, "line": "A & B", "anchor": "A_&_B"}],
        "fetched_at": "2026-12-23T10:15:00Z",
    }
    (query,) = wiki.queries
    assert (query["action"], query["page"]) == ("parse", "Plague's End")
    assert query["prop"] == "text|displaytitle|sections|revid|jsconfigvars"
    assert (query["redirects"], query["disableeditsection"]) == ("1", "1")


@pytest.mark.parametrize(
    "title", ["", "x" * 201, "https://evil.example/w/Bank", "Bank\n", "a|b", "javascript:alert(1)"]
)
def test_only_titles_are_asked_for(reader: Client, wiki: FakeWiki, title: str) -> None:
    # "Bank\n" is fine once trimmed, which shows that nothing else about it reaches the wiki.
    wiki.render("Bank", "x")
    reader.get("/wiki/page", 200 if title == "Bank\n" else 422, title=title)
    assert [q["page"] for q in wiki.queries] == (["Bank"] if title == "Bank\n" else [])


def test_a_title_can_not_add_parameters(reader: Client, wiki: FakeWiki) -> None:
    reader.get("/wiki/page", 404, title="Bank&action=query&page=Other")
    (query,) = wiki.queries
    assert (query["action"], query["page"]) == ("parse", "Bank&action=query&page=Other")


@pytest.mark.parametrize("code", ["missingtitle", "invalidtitle", "pagecannotexist"])
def test_a_page_the_wiki_does_not_have(reader: Client, upstream: FakeUpstream, code: str) -> None:
    answer = {"error": {"code": code, "info": "No"}}
    upstream.handlers[WIKI] = lambda _: httpx.Response(200, json=answer)
    assert reader.get("/wiki/page", 404, title="Nowhere")["error"]["code"] == "not_found"


@pytest.mark.parametrize(
    "answer",
    [
        {"error": {"code": "internal_api_error", "info": "Oops"}},
        {},
        {"parse": None},
        {"parse": {"title": "Bank"}},
        {"parse": {"title": "Bank", "text": {"*": "x"}, "sections": []}},
        {"parse": {"title": "Bank", "text": "x", "sections": [{"line": "x"}]}},
    ],
)
def test_an_answer_that_makes_no_sense_is_not_kept(
    reader: Client, upstream: FakeUpstream, answer: dict[str, Any], wiki: FakeWiki
) -> None:
    upstream.handlers[WIKI] = lambda _: httpx.Response(200, json=answer)
    assert reader.get("/wiki/page", 502, title="Bank")["error"]["code"] == "upstream_error"
    wiki.render("Bank", "fine")
    upstream.handlers[WIKI] = wiki.answer
    assert reader.get("/wiki/page", title="Bank")["from_cache"] is False


def test_a_page_too_long_to_show(
    reader: Client, wiki: FakeWiki, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("rs3_workbench.adapters.wiki_pages.MAX_ARTICLE_CHARS", 5)
    wiki.render("Bank", "123456")
    assert "too long" in reader.get("/wiki/page", 502, title="Bank")["error"]["message"]


def test_articles_survive_a_restart(
    boot: Callable[..., Client], upstream: FakeUpstream, wiki: FakeWiki
) -> None:
    wiki.render("Bank", "x")
    upstream.handlers[WIKI] = wiki.answer
    boot().get("/wiki/page", title="Bank")
    upstream.handlers.clear()
    assert boot().get("/wiki/page", title="Bank")["from_cache"] is True


# -------------------------------------------------------------------------------- the cache


async def test_a_redirect_is_remembered(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki
) -> None:
    wiki.render("Whips", "all of them")
    wiki.rendered["Whip"] = wiki.rendered["Whips"]
    assert (await sync.read_article("Whip")).page == "Whips"
    assert [await read(sync, "Whip"), await read(sync, "Whips")] == [
        ("all of them", True),
        ("all of them", True),
    ]
    assert saved(knowledge) == ["Whips"]


async def test_titles_that_differ_only_in_case_are_different_pages(
    sync: WikiSync, wiki: FakeWiki
) -> None:
    wiki.render("Nova", "a star")
    wiki.render("NOVA", "an acronym")
    for _ in range(2):
        assert (await read(sync, "Nova"))[0] == "a star"
        assert (await read(sync, "NOVA"))[0] == "an acronym"


async def test_an_old_copy_is_replaced_or_used_if_there_is_no_better(
    sync: WikiSync, wiki: FakeWiki, clock: FakeClock
) -> None:
    wiki.render("Bank", "old")
    await read(sync)
    wiki.render("Bank", "new")
    clock.advance(hours=23)
    assert await read(sync) == ("old", True)
    clock.advance(hours=1)
    wiki.fail_when = "parse"
    assert await read(sync) == ("old", True)
    with pytest.raises(UpstreamError):
        await read(sync, "Another")
    wiki.fail_when = None
    assert await read(sync) == ("new", False)
    clock.advance(hours=24)
    del wiki.rendered["Bank"]
    with pytest.raises(NotFoundError):  # not a failure to reach it: it says that it's gone
        await read(sync)


async def test_an_edit_seen_by_a_sync_lets_go_of_the_saved_copy(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    await sync.run_incremental()
    clock.advance(hours=1)
    for title in ("Bank", "Update:News", "Moved", "Target", "Untouched"):
        wiki.render(title, "old")
        await read(sync, title)
    wiki.render("Untouched too", "old")
    wiki.rendered["Redirect"] = wiki.rendered["Untouched too"]
    await read(sync, "Redirect")

    clock.advance(minutes=30)
    wiki.change(1, "Bank")
    wiki.change(2, "Update:News", ns=112)
    wiki.change(3, "Moved", logtype="move", logparams={"target_title": "Target"})
    wiki.change(4, "Redirect")
    wiki.render("Bank", "new")
    assert (await sync.run_incremental()).status == "ok"

    assert saved(knowledge) == ["Untouched", "Untouched too"]
    assert await read(sync) == ("new", False)
    assert (await read(sync, "Redirect"))[1] is False  # it may lead elsewhere now


async def test_a_failed_sync_lets_go_of_nothing(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    await sync.run_incremental()
    wiki.render("Bank", "old")
    await read(sync)
    wiki.change(1, "Bank")
    wiki.fail_when = "recentchanges"
    assert (await sync.run_incremental()).status == "failed"
    assert saved(knowledge) == ["Bank"]


async def test_nothing_is_kept_when_the_changes_are_no_longer_known(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    await sync.run_incremental()
    wiki.render("Bank", "old")
    await read(sync)
    clock.advance(days=31)
    assert (await sync.run_incremental()).mode == "full_verification"
    assert saved(knowledge) == []


async def test_what_was_read_before_a_sync_is_shown_but_not_kept(
    knowledge: Database, clock: FakeClock
) -> None:
    """The sync may have used up the only news of an edit made since."""
    wiki = HeldWiki(clock)
    wiki.render("Bank", "old")
    sync = sync_with(knowledge, wiki, clock)
    reading = asyncio.create_task(read(sync))
    await wiki.asked.wait()
    slot = sync.reserve()
    wiki.release.set()
    assert await reading == ("old", False)
    assert saved(knowledge) == []
    # One that is asked for during a sync is at least as new as anything it knows.
    assert await read(sync) == ("old", False)
    assert saved(knowledge) == ["Bank"]
    sync.release(slot)
    with pytest.raises(InvalidStateError), sync._publishing(slot):
        pass


class SlowParsing:
    """Holds on to what the wiki answered if it has this text in it, until told to let go."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, text: str) -> None:
        self.has_answer = asyncio.Event()
        self.release = threading.Event()
        loop, parse = asyncio.get_running_loop(), wiki_pages.parse_rendered

        def slowly(payload: dict[str, Any]) -> RenderedPage:
            page = parse(payload)
            if text in page.html:
                loop.call_soon_threadsafe(self.has_answer.set)
                assert self.release.wait(10)
            return page

        monkeypatch.setattr(wiki_pages, "parse_rendered", slowly)


@pytest.mark.parametrize(
    ("first", "second"),
    [("Whips", "Whips"), ("Whip", "Whip"), ("Whip", "Whips"), ("Whips", "Whip")],
)
async def test_a_read_that_took_longer_does_not_undo_a_newer_one(
    sync: WikiSync, wiki: FakeWiki, monkeypatch: pytest.MonkeyPatch, first: str, second: str
) -> None:
    def edit(html: str, revid: int) -> None:
        wiki.render("Whips", html, revid)
        wiki.rendered["Whip"] = wiki.rendered["Whips"]

    parsing = SlowParsing(monkeypatch, "old")
    edit("old", 1)
    slow = asyncio.create_task(read(sync, first))
    await parsing.has_answer.wait()
    edit("new", 2)
    assert await read(sync, second) == ("new", False)
    parsing.release.set()
    assert await slow == ("new", True)
    assert await read(sync, second) == ("new", True)
    assert await read(sync, "Whips") == ("new", True)


async def test_an_older_revision_never_replaces_a_newer_one_even_if_asked_for_later(
    sync: WikiSync, clock: FakeClock
) -> None:
    """Such as from a server of the wiki that is behind the others."""
    first, second = Read("Bank", 0), Read("Bank", 1)
    sync.articles.reads += [first, second]
    for read_, revid, html in [(first, 2, "new"), (second, 1, "old")]:
        page = RenderedPage("Bank", "Bank", 1000, revid, [], html)
        sync.articles.keep(read_, Saved(page, clock()), sync.articles._moment())
    assert await read(sync) == ("new", True)


async def test_a_template_edit_leaves_the_revision_and_the_later_read_counts(
    sync: WikiSync, wiki: FakeWiki, monkeypatch: pytest.MonkeyPatch
) -> None:
    parsing = SlowParsing(monkeypatch, "old")
    wiki.render("Bank", "old", revid=7)
    slow = asyncio.create_task(read(sync))
    await parsing.has_answer.wait()
    wiki.render("Bank", "new", revid=7)
    await read(sync)
    parsing.release.set()
    assert await slow == ("new", True)
    assert await read(sync) == ("new", True)


def revision(sync: WikiSync, title: str) -> int | None:
    saved_ = sync.articles.load(title)
    return saved_.page.revid if saved_ else None


async def test_a_read_that_starts_late_finds_what_was_saved_after_it_looked(
    sync: WikiSync, wiki: FakeWiki, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Between finding nothing saved and asking the wiki, it isn't among the reads under way."""
    load, has_looked, go_on = sync.articles.load, asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()

    def slowly(title: str) -> Saved[RenderedPage] | None:
        found = load(title)
        if title == "Whip":
            loop.call_soon_threadsafe(has_looked.set)
            assert go_on.wait(10)
        return found

    monkeypatch.setattr(sync.articles, "load", slowly)
    late = asyncio.create_task(sync.read_article("Whip"))
    await has_looked.wait()
    assert sync.articles.reads == []
    wiki.render("Whips", "new", revid=2)
    assert await read(sync, "Whips") == ("new", False)

    wiki.render("Whips", "old", revid=1)  # from a server that is behind
    wiki.rendered["Whip"] = wiki.rendered["Whips"]
    go_on.set()
    article = await late
    assert (article.page, article.revid, article.html) == ("Whips", 2, "new")
    assert article.from_cache is True
    assert await read(sync, "Whips") == ("new", True)
    assert revision(sync, "Whips") == 2


@pytest.mark.parametrize("hours", [1, 25])
@pytest.mark.parametrize("title", ["Whip", "Whips"])
async def test_a_saved_revision_is_not_replaced_by_an_older_one(
    sync: WikiSync, wiki: FakeWiki, clock: FakeClock, title: str, hours: int
) -> None:
    wiki.render("Whips", "new", revid=2)
    before = await sync.read_article("Whips")
    clock.advance(hours=hours)
    wiki.render("Whips", "old", revid=1)
    wiki.rendered["Whip"] = wiki.rendered["Whips"]
    # As old as it is, and not as if it had just been fetched.
    assert await sync.read_article(title) == before.model_copy(update={"from_cache": True})
    assert revision(sync, "Whips") == 2

    clock.advance(hours=25)
    wiki.render("Whips", "newest", revid=3)
    wiki.rendered["Whip"] = wiki.rendered["Whips"]
    assert await read(sync, title) == ("newest", False)
    assert await read(sync, "Whips") == ("newest", True)


async def test_a_page_that_was_moved_is_not_brought_back_under_its_old_name(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki
) -> None:
    wiki.render("Whip", "old", revid=1)
    wiki.render("Whips", "new", revid=2, pageid=wiki.id_of("Whip"))
    await read(sync, "Whips")
    assert (await sync.read_article("Whip")).page == "Whips"
    assert saved(knowledge) == ["Whips"]


async def test_a_page_made_anew_under_the_same_name_replaces_the_one_before(
    sync: WikiSync, wiki: FakeWiki, clock: FakeClock
) -> None:
    wiki.render("Bank", "deleted", revid=9)
    await read(sync)
    clock.advance(hours=25)
    wiki.render("Bank", "other", revid=3, pageid=wiki.id_of("Bank") + 500)
    assert await read(sync) == ("other", False)
    assert await read(sync) == ("other", True)


async def test_a_later_revision_is_shown_even_if_a_sync_got_in_between(
    knowledge: Database, clock: FakeClock
) -> None:
    wiki = HeldWiki(clock)
    wiki.release.set()
    wiki.render("Whips", "new", revid=2)
    sync = sync_with(knowledge, wiki, clock)
    await read(sync, "Whips")
    wiki.asked.clear()
    wiki.release.clear()
    wiki.render("Whips", "old", revid=1)
    wiki.rendered["Whip"] = wiki.rendered["Whips"]
    reading = asyncio.create_task(read(sync, "Whip"))
    await wiki.asked.wait()
    sync.release(sync.reserve())
    wiki.release.set()
    assert await reading == ("new", True)


async def test_a_redirect_that_leads_elsewhere_by_now_is_not_turned_back(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, monkeypatch: pytest.MonkeyPatch
) -> None:
    parsing = SlowParsing(monkeypatch, "all of them")
    wiki.render("Whips", "all of them", revid=9)
    wiki.render("Abyssal whip", "one of them", revid=3)  # lower, which says nothing here
    wiki.rendered["Whip"] = wiki.rendered["Whips"]
    slow = asyncio.create_task(read(sync, "Whip"))
    await parsing.has_answer.wait()
    wiki.rendered["Whip"] = wiki.rendered["Abyssal whip"]
    assert await read(sync, "Whip") == ("one of them", False)
    await read(sync, "Abyssal whip")
    parsing.release.set()
    assert await slow == ("all of them", False)
    assert await read(sync, "Whip") == ("one of them", True)
    assert saved(knowledge) == ["Abyssal whip"]


async def test_reads_of_different_pages_leave_each_other_alone(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, monkeypatch: pytest.MonkeyPatch
) -> None:
    parsing = SlowParsing(monkeypatch, "slow")
    wiki.render("Bank", "slow")
    wiki.render("Whip", "quick", revid=2)
    slow = asyncio.create_task(read(sync))
    await parsing.has_answer.wait()
    await read(sync, "Whip")
    parsing.release.set()
    await slow
    assert saved(knowledge) == ["Bank", "Whip"]


async def test_a_cancelled_read_saves_nothing_afterwards(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki
) -> None:
    """Its thread goes on waiting for the write lock, and no longer hears of newer copies."""
    wiki.render("Bank", "old")
    keep, is_waiting = sync.articles.keep, asyncio.Event()
    loop, go_on, is_done = asyncio.get_running_loop(), threading.Event(), asyncio.Event()

    def late(*args: Any) -> None:
        loop.call_soon_threadsafe(is_waiting.set)
        assert go_on.wait(10)
        keep(*args)
        loop.call_soon_threadsafe(is_done.set)

    sync.articles.keep = late  # type: ignore[method-assign]
    cancelled = asyncio.create_task(read(sync))
    await is_waiting.wait()
    cancelled.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await cancelled
    sync.articles.keep = keep  # type: ignore[method-assign]
    wiki.render("Bank", "new", revid=2)
    await read(sync)
    go_on.set()
    await is_done.wait()
    assert await read(sync) == ("new", True)
    assert sync.articles.reads == []


async def test_only_so_many_are_kept(
    sync: WikiSync,
    knowledge: Database,
    wiki: FakeWiki,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(articles, "MAX_ARTICLES", 2)
    for title in ("One", "Two", "Three"):
        wiki.render(title, "x")
        await read(sync, title)
        clock.advance(minutes=1)
    assert saved(knowledge) == ["Three", "Two"]


async def test_what_an_earlier_sanitiser_let_through_is_never_served(
    sync: WikiSync, wiki: FakeWiki, monkeypatch: pytest.MonkeyPatch
) -> None:
    wiki.render("Bank", "x")
    await read(sync)
    monkeypatch.setattr(articles, "SANITISER_VERSION", articles.SANITISER_VERSION + 1)
    wiki.fail_when = "parse"
    with pytest.raises(UpstreamError):  # not even when there is nothing else
        await read(sync)


def test_search_is_bounded_and_returns_plain_text(reader: Client, wiki: FakeWiki) -> None:
    wiki.found["ore"] = [{"title": f"Ore {i}", "snippet": "<b>Mining</b> ore"} for i in range(13)]
    hits = reader.get("/wiki/search", q=" ore ", limit=12)
    assert len(hits) == 12
    assert hits[0] == {
        "title": "Ore 0",
        "snippet": "Mining ore",
        "url": "https://runescape.wiki/w/Ore_0",
    }
    assert reader.get("/wiki/search", q="ore", limit=1) == hits[:1]
    assert reader.get("/wiki/search", q="absent") == []
    for query in ("", " ", "x" * 121):
        reader.get("/wiki/search", 422, q=query)
    for limit in (0, 13):
        reader.get("/wiki/search", 422, q="ore", limit=limit)


def test_search_when_offline(client: Client) -> None:
    assert client.get("/wiki/search", 502, q="ore")["error"]["code"] == "upstream_error"


@pytest.mark.parametrize("wrapped", [False, True])
def test_infobox_map_is_reconstructed_and_cached(
    reader: Client, wiki: FakeWiki, wrapped: bool
) -> None:
    title = "Rellekka Hunter area"
    container = "mw-kartographer-container"
    classes = "mw-kartographer-map" + ("" if wrapped else f" {container} center")
    before, after = (f'<div class="{container}">', "</div>") if wrapped else ("", "")
    wiki.render(
        title,
        f"""<table class="rsw-infobox"><tr><th>Map</th><td>
        {before}<a class="{classes}" onclick="evil()"
           data-lat="3800" data-lon="2700" data-plane="1"
           data-mapid="0" data-zoom="3" data-overlays='["hunt"]'
           style="background:url(https://maps.runescape.wiki/rs/versions/2026-12-21/x)"><script>evil()</script></a>
        {after}</td></tr></table><div class="wiki-map-slot" data-wiki-map="8"></div>""",
        jsconfigvars={
            "wgKartographerLiveData": {
                "hunt": [
                    {"geometry": {"type": "Point", "coordinates": [2701, 3802]}},
                    {
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [[[2700, 3800], [2700, 3803], [2703, 3801]]],
                        }
                    },
                ]
            }
        },
    )
    for cached in (False, True):
        page = reader.get("/wiki/page", title=title)
        assert page["from_cache"] is cached
        assert page["map_version"] == "2026-12-21"
        assert page["html"].count("data-wiki-map") == 1
        assert '<div class="wiki-map-slot" data-wiki-map="0"></div>' in page["html"]
        assert all(x not in page["html"] for x in ("style=", "evil", "onclick", "<script"))
        (spot,) = page["maps"]
        assert spot["points"] == [[2701, 3802]]
        assert spot["polygons"] == [[[2700, 3800], [2700, 3803], [2703, 3801]]]
        assert (spot["map_id"], spot["plane"], spot["zoom"], spot["label"]) == (0, 1, 3, title)
