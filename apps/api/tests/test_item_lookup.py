"""Asking about an item that the local data has never heard of."""

import asyncio
import json
import time
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from rs3_workbench.adapters.wiki_bucket import BUCKETS, load_snapshot
from rs3_workbench.llm.schemas import ToolCall
from rs3_workbench.llm.tool_registry import (
    MAX_ITEM_CHECKS,
    MAX_WIKI_REQUESTS,
    EvidenceCard,
    Tool,
    ToolArgs,
    ToolContext,
    ToolRegistry,
)
from rs3_workbench.modules.items import tools
from rs3_workbench.modules.items.tools import is_plain_name
from rs3_workbench.sync.incremental import WikiSync
from rs3_workbench.sync.seed import GOLDEN_DIR
from tests.fakes import START, Client, FakeUpstream, FakeWiki, ScriptedModel, serve_catalogues

NOTHING = "No source on record"


@pytest.fixture
def wiki(wiki: FakeWiki, upstream: FakeUpstream) -> FakeWiki:
    """Serving the same rows as the bundled sample, which is not loaded."""
    wiki.buckets = {name: [] for name in BUCKETS} | load_snapshot(GOLDEN_DIR / "buckets.json")
    upstream.handlers["runescape.wiki"] = wiki.answer
    return wiki


@pytest.fixture
def empty(boot: Callable[..., Client], model: ScriptedModel, wiki: FakeWiki) -> Client:
    client = boot(llm=model)
    client.post("/llm/profiles/env/default")
    return client


def ask(player: Client, model: ScriptedModel, *items: str) -> list[str]:
    """What the model is told about each item, all looked up in one answer."""
    model.turns.clear()
    model.calls(*(("get_item_sources", {"item": item}) for item in items))
    model.says("Smith it [E1].")
    answer = player.post("/ask", question="How do I get that?")
    assert answer["error"] is None
    return model.tool_results()


def sync_of(client: Client) -> WikiSync:
    return client.http.app.state.services.sync  # type: ignore[attr-defined]


def test_known_items_never_reach_the_wiki(
    player: Client, model: ScriptedModel, wiki: FakeWiki
) -> None:
    (rune,) = ask(player, model, "rune bar")
    # By an alias, by the page several variants share, and one with no source at all.
    ask(player, model, "butter", "Super restore", "Simple parts")
    assert "Getting Rune bar" in rune
    assert wiki.queries == []


def test_a_missing_item_is_fetched_once_and_then_known(
    empty: Client, model: ScriptedModel, wiki: FakeWiki, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetched = []
    fetch = WikiSync.fetch_item

    async def counting(self: WikiSync, name: str, **how: Any) -> dict[str, int]:
        fetched.append(name)
        return await fetch(self, name, **how)

    monkeypatch.setattr(WikiSync, "fetch_item", counting)
    player = empty.add_account("Iron A", "ironman")
    (first,) = ask(player, model, "rune bar")
    assert "[E1] Getting Rune bar" in first
    assert NOTHING not in first
    assert fetched == ["rune bar"]
    wiki.queries.clear()
    assert ask(player, model, "Rune bar") == [first]
    assert fetched == ["rune bar"]
    assert wiki.queries == []


@pytest.mark.parametrize(
    "mode", ["main", "ironman", "hardcore_ironman", "group_ironman", "competitive_gim"]
)
def test_fetched_items_obey_the_account_policy(
    empty: Client, model: ScriptedModel, mode: str
) -> None:
    (told,) = ask(empty.add_account("Player A", mode), model, "Rune bar")
    is_main = mode == "main"
    assert ("- Buy on the Grand Exchange" in told) is is_main
    assert ("Grand Exchange purchase: not available" in told) is not is_main


def test_fetched_facts_are_the_ones_the_items_tab_shows(
    empty: Client, model: ScriptedModel
) -> None:
    player = empty.add_account("Iron A", "ironman")
    (told,) = ask(player, model, "rune bar")
    root = player.get("/items/acquisition", item="Rune bar")["root"]
    assert root["routes"]
    assert all(f"- {route['title']}" in told for route in root["routes"][: tools.ROUTES_SHOWN])


def test_an_item_newer_than_a_complete_catalogue_is_found(
    empty: Client, model: ScriptedModel, wiki: FakeWiki
) -> None:
    serve_catalogues(wiki)
    everything = wiki.buckets
    wiki.buckets = {
        name: [row for row in rows if "Rune bar" not in json.dumps(row)]
        for name, rows in everything.items()
    }
    empty.post("/sync/buckets", 202)
    deadline = time.monotonic() + 10
    while empty.get("/sync/status")["running"]:
        assert time.monotonic() < deadline, "the download never ended"
        time.sleep(0.01)
    wiki.buckets = everything
    player = empty.add_account("Main A")
    (told,) = ask(player, model, "Rune bar")
    assert "Buy on the Grand Exchange" in told
    assert "needs" in told  # so its recipe came along
    buckets = empty.get("/sync/status")["buckets"]
    assert {bucket["coverage"] for bucket in buckets.values()} == {"full"}

    # What the complete catalogues don't have and the wiki doesn't either costs two requests.
    wiki.queries.clear()
    assert NOTHING in ask(player, model, "No such thing")[0]
    assert len(wiki.queries) == 2


def test_nothing_is_fetched_during_a_sync(
    empty: Client, model: ScriptedModel, wiki: FakeWiki, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(WikiSync, "is_running", property(lambda _: True))
    (told,) = ask(empty.add_account("Main A"), model, "Rune bar")
    assert NOTHING in told
    assert wiki.queries == []


@pytest.mark.parametrize("problem", ["offline", "http", "payload", "crash"])
def test_a_wiki_in_trouble_is_only_a_gap_in_the_facts(
    empty: Client,
    model: ScriptedModel,
    wiki: FakeWiki,
    upstream: FakeUpstream,
    monkeypatch: pytest.MonkeyPatch,
    problem: str,
) -> None:
    if problem == "offline":
        upstream.handlers.clear()
    elif problem == "http":
        wiki.fail_when = "bucket"
    elif problem == "payload":
        wiki.buckets.clear()  # an error inside an HTTP 200
    else:

        async def crash(self: WikiSync, name: str, **_: Any) -> dict[str, int]:
            raise KeyError(name)

        monkeypatch.setattr(WikiSync, "fetch_item", crash)
    upstream.requests.clear()
    told = ask(empty.add_account("Main A"), model, "Rune bar", "Steel bar")
    assert all(NOTHING in card for card in told)
    # Having failed once, it isn't tried again in the same answer.
    to_wiki = [r for r in upstream.requests if r.url.host == "runescape.wiki"]
    assert len(to_wiki) == (0 if problem == "crash" else 1)


def test_a_slow_wiki_is_not_waited_for(
    empty: Client, model: ScriptedModel, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def hang(self: WikiSync, name: str, **_: Any) -> dict[str, int]:
        await asyncio.sleep(60)
        raise AssertionError("still waiting")

    monkeypatch.setattr(tools, "WIKI_TIMEOUT_S", 0.05)
    monkeypatch.setattr(WikiSync, "fetch_item", hang)
    assert NOTHING in ask(empty.add_account("Main A"), model, "Rune bar")[0]


def test_one_answer_gets_one_item_from_the_wiki(
    empty: Client, model: ScriptedModel, wiki: FakeWiki
) -> None:
    player = empty.add_account("Main A")
    wiki.queries.clear()
    told = ask(player, model, "Rune bar", "Steel bar")
    assert [NOTHING in card for card in told] == [False, True]
    # One to find out that there is one, five for all there is to know about it, and one to find
    # out about the other. The two that are left then would only get some of that one.
    assert len(wiki.queries) == 7
    assert NOTHING not in ask(player, model, "Steel bar")[0]  # a new question, a new allowance


@pytest.mark.parametrize(
    ("failures", "is_found", "requests"),
    [
        ({"infobox_item": 1}, True, 8),
        ({"infobox_item": 9}, False, 4),  # two for each of them, as nobody knows of either
        ({"recipe": 1}, True, 8),  # its drops take one of those that are for anything
        ({"dropsline": 9}, False, 9),
        ({}, True, 7),
    ],
)
def test_an_item_that_takes_too_many_requests_is_not_saved_in_part(
    boot: Callable[..., Client],
    model: ScriptedModel,
    upstream: FakeUpstream,
    wiki: FakeWiki,
    failures: dict[str, int],
    is_found: bool,
    requests: int,
) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        for bucket, left in failures.items():
            if left and f"bucket('{bucket}')" in request.url.params["query"]:
                failures[bucket] -= 1
                return httpx.Response(503, headers={"Retry-After": "0"})
        return wiki.answer(request)

    upstream.handlers["runescape.wiki"] = answer
    server = boot(llm=model, upstream_max_retries=3)
    server.post("/llm/profiles/env/default")
    # Whatever comes of the first, there isn't enough left for the second.
    told = ask(server.add_account("Main A"), model, "Rune bar", "Steel bar")
    assert [NOTHING not in card for card in told] == [is_found, False]
    assert sum(r.url.host == "runescape.wiki" for r in upstream.requests) == requests
    buckets = server.get("/sync/status")["buckets"].values()
    assert any(bucket["rows"] for bucket in buckets) is is_found


@pytest.mark.parametrize("failures", [0, 1, 2, 3])
def test_two_attempts_are_all_that_an_unknown_item_gets(
    boot: Callable[..., Client],
    model: ScriptedModel,
    upstream: FakeUpstream,
    wiki: FakeWiki,
    failures: int,
) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if len(upstream.requests) <= failures:
            return httpx.Response(503, headers={"Retry-After": "0"})
        return wiki.answer(request)

    upstream.handlers["runescape.wiki"] = answer
    server = boot(llm=model, upstream_max_retries=3)
    server.post("/llm/profiles/env/default")
    player = server.add_account("Main A")
    upstream.requests.clear()
    assert NOTHING in ask(player, model, "Imaginary plank")[0]
    assert len(upstream.requests) == MAX_ITEM_CHECKS == 2
    assert not any(b["rows"] for b in server.get("/sync/status")["buckets"].values())


@pytest.mark.parametrize("failures", [0, 1, 2, 3])
def test_nor_does_it_get_more_by_being_asked_for_again(
    boot: Callable[..., Client],
    model: ScriptedModel,
    upstream: FakeUpstream,
    wiki: FakeWiki,
    failures: int,
) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if len(upstream.requests) <= failures:
            return httpx.Response(503, headers={"Retry-After": "0"})
        return wiki.answer(request)

    upstream.handlers["runescape.wiki"] = answer
    server = boot(llm=model, upstream_max_retries=3)
    server.post("/llm/profiles/env/default")
    player = server.add_account("Main A")
    upstream.requests.clear()
    plank = ("get_item_sources", {"item": "Imaginary plank"})
    model.calls(plank, ("get_item_sources", {"item": " imaginary  PLANK", "quantity": 7}))
    model.calls(plank)
    model.calls(*(("search_wiki", {"query": query}) for query in ("one", "two", "three", "four")))
    model.says("There is none.")
    player.post("/ask", question="How do I get that?")
    told = model.tool_results()
    assert all(NOTHING in card for card in told[:3])
    # So that the rest is there for other things.
    asked = [request.url.params["action"] for request in upstream.requests]
    assert asked == ["bucket"] * MAX_ITEM_CHECKS + ["query"] * (MAX_WIKI_REQUESTS - MAX_ITEM_CHECKS)
    assert not told[3].startswith("ERROR")
    assert told[-1] == "ERROR: That is enough looking up for one answer"


def test_an_item_that_turned_up_in_the_meantime_is_read_from_here(
    empty: Client, model: ScriptedModel, wiki: FakeWiki, monkeypatch: pytest.MonkeyPatch
) -> None:
    everything, wiki.buckets = wiki.buckets, {name: [] for name in wiki.buckets}
    player = empty.add_account("Main A")
    ask_wiki = tools._ask_wiki
    results = []

    async def then_somebody_fetches_it(ctx: ToolContext, item: str, sync: WikiSync) -> bool:
        results.append(await ask_wiki(ctx, item, sync))
        if len(results) == 2:
            wiki.buckets, ctx.wiki_requests_left = everything, 9  # as it isn't this answer's
            await sync.fetch_item("Rune bar")
        return results[-1]

    monkeypatch.setattr(tools, "_ask_wiki", then_somebody_fetches_it)
    told = ask(player, model, "Rune bar", "Rune bar", "Rune bar")
    assert [NOTHING in card for card in told] == [True, True, False]
    assert results == [True, False]  # the third time it was known


def test_the_wiki_s_first_answer_can_be_enough_to_go_on(
    boot: Callable[..., Client], model: ScriptedModel, upstream: FakeUpstream, wiki: FakeWiki
) -> None:
    """One failure and one page with the item on it: then the limit for unknown ones is over."""
    upstream.handlers["runescape.wiki"] = lambda request: (
        httpx.Response(503, headers={"Retry-After": "0"})
        if len(upstream.requests) == 1
        else wiki.answer(request)
    )
    server = boot(llm=model, upstream_max_retries=3)
    server.post("/llm/profiles/env/default")
    player = server.add_account("Main A")
    upstream.requests.clear()
    assert NOTHING not in ask(player, model, "Rune bar")[0]
    assert len(upstream.requests) == 7


@pytest.mark.parametrize(
    ("moved", "requests"),
    [
        ("infobox_item", 1),  # after which it isn't asked again
        ("recipe", 3),
        ("dropsline", 6),
    ],
)
def test_an_item_is_not_fetched_by_way_of_redirects(
    empty: Client,
    model: ScriptedModel,
    upstream: FakeUpstream,
    wiki: FakeWiki,
    moved: str,
    requests: int,
) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        is_there = request.url.path == "/current/api.php"
        if is_there or f"bucket('{moved}')" not in request.url.params["query"]:
            return wiki.answer(request)
        there = request.url.copy_with(path="/current/api.php")
        return httpx.Response(301, headers={"Location": str(there)})

    upstream.handlers["runescape.wiki"] = answer
    player = empty.add_account("Main A")
    assert all(NOTHING in card for card in ask(player, model, "Rune bar", "Steel bar"))
    assert sum(r.url.host == "runescape.wiki" for r in upstream.requests) == requests
    buckets = empty.get("/sync/status")["buckets"].values()
    assert not any(bucket["rows"] for bucket in buckets)
    # An administrator who fetches it isn't counted, and gets there.
    empty.post("/items/fetch", params={"item": "Rune bar"})
    assert any(b["rows"] for b in empty.get("/sync/status")["buckets"].values())


@pytest.mark.parametrize(
    "name",
    ["Rune bar", "Super restore (4)", "Guthix's gift", "1/2 anchovy pizza", "Rune platebody + 5"],
)
def test_item_names_may_be_looked_up(name: str) -> None:
    assert is_plain_name(name)


@pytest.mark.parametrize(
    "name",
    [
        "https://evil.example/x",
        "//evil.example",
        "www.evil.example",
        "Rune\nbar",
        "Rune\x00bar",
        "Rune\u202ebar",
        "[[Rune bar]]",
        "{{Rune bar}}",
        "Rune|bar",
        "Rune\\bar",
        "'')",
        "   ",
    ],
)
def test_anything_else_stays_here(
    empty: Client, model: ScriptedModel, wiki: FakeWiki, name: str
) -> None:
    assert not is_plain_name(name)
    assert NOTHING in ask(empty.add_account("Main A"), model, name)[0]
    assert wiki.queries == []


# ------------------------------------------------------------------ sync and async tools


async def test_tools_may_be_async(monkeypatch: pytest.MonkeyPatch) -> None:
    def card(title: str) -> list[EvidenceCard]:
        return [EvidenceCard(kind="item", title=title, facts=["A fact"])]

    async def slow(ctx: ToolContext, args: ToolArgs) -> list[EvidenceCard]:
        return card("async")

    async def broken(ctx: ToolContext, args: ToolArgs) -> list[EvidenceCard]:
        raise RuntimeError("private detail")

    registry = ToolRegistry()
    handlers: dict[str, Any] = {
        "sync": lambda ctx, args: card("sync"),
        "async": slow,
        "wrapped": lambda ctx, args: slow(ctx, args),
        "broken": broken,
    }
    for name, handler in handlers.items():
        registry.add_tool(Tool(name, "", ToolArgs, handler))
    ctx = ToolContext(account=None, now=START)  # type: ignore[arg-type]
    results = {name: await registry.execute(ctx, ToolCall(id=name, name=name)) for name in handlers}
    assert results["sync"].content.startswith("[E1] sync")
    assert results["async"].content.startswith("[E2] async")
    assert results["wrapped"].content == results["async"].content
    assert results["broken"].is_error
    assert "private" not in results["broken"].content
