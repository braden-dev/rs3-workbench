"""Asking about an item that the local data has never heard of."""

import asyncio
import json
import time
from collections.abc import Callable
from typing import Any

import pytest

from rs3_workbench.adapters.wiki_bucket import load_snapshot
from rs3_workbench.llm.schemas import ToolCall
from rs3_workbench.llm.tool_registry import EvidenceCard, Tool, ToolArgs, ToolContext, ToolRegistry
from rs3_workbench.modules.items import tools
from rs3_workbench.modules.items.tools import is_plain_name
from rs3_workbench.sync.incremental import WikiSync
from rs3_workbench.sync.seed import GOLDEN_DIR
from tests.fakes import START, Client, FakeUpstream, FakeWiki, ScriptedModel

NOTHING = "No source on record"


@pytest.fixture
def wiki(wiki: FakeWiki, upstream: FakeUpstream) -> FakeWiki:
    """Serving the same rows as the bundled sample, which is not loaded."""
    wiki.buckets = load_snapshot(GOLDEN_DIR / "buckets.json")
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

    async def counting(self: WikiSync, name: str) -> dict[str, int]:
        fetched.append(name)
        return await fetch(self, name)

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

        async def crash(self: WikiSync, name: str) -> dict[str, int]:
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
    async def hang(self: WikiSync, name: str) -> dict[str, int]:
        await asyncio.sleep(60)
        raise AssertionError("still waiting")

    monkeypatch.setattr(tools, "WIKI_TIMEOUT_S", 0.05)
    monkeypatch.setattr(WikiSync, "fetch_item", hang)
    assert NOTHING in ask(empty.add_account("Main A"), model, "Rune bar")[0]


def test_one_answer_asks_the_wiki_about_two_items_at_most(
    empty: Client, model: ScriptedModel
) -> None:
    player = empty.add_account("Main A")
    told = ask(player, model, "Rune bar", "Steel bar", "Cheesecake")
    assert [NOTHING in card for card in told] == [False, False, True]
    assert NOTHING not in ask(player, model, "Cheesecake")[0]  # a new question, a new allowance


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
