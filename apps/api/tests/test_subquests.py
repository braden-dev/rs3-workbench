"""Quests that are only the sum of their subquests, each of which has the guide to follow."""

from typing import Any

import pytest

from rs3_workbench.adapters.wiki_pages import PageSource, QuickGuide, parse_quick_guide
from rs3_workbench.db.connection import Database
from rs3_workbench.db.guides import load_guide, save_guide
from rs3_workbench.sync.incremental import WikiSync
from tests.fakes import Client, FakeClock, FakeUpstream, FakeWiki

RFD = "Recipe for Disaster"
DOD = "Dimension of Disaster"
MAGIC = "That Old Black Magic"

# Each has its own way of naming the guides, as on the wiki.
RFD_GUIDE = """{{Quick guide}}
'''Recipe for Disaster''' is ten quests in one, see [[Cook's Assistant/Quick guide]].
==Overview==
{{Quest details|requirements=* {{Skillreq|Cooking|70}}
* [[Desert Treasure/Quick guide|Desert Treasure]]}}
==Subquests==
* [[Recipe for Disaster: Another Cook's Quest/Quick guide|Another Cook's Quest]]
* {{QuestIcon|Recipe for Disaster: Freeing the Mountain Dwarf/Quick guide}}
* [[Recipe for Disaster: Freeing_Evil Dave/Quick guide]]
<!-- * [[Recipe for Disaster: Someday/Quick guide]] -->
* [[Recipe for Disaster: Another Cook's Quest/Quick guide|The first one]], once more
* After [[Desert Treasure/Quick guide|Desert Treasure]] and [[Culinaromancer]]
==Rewards==
* [[Recipe for Disaster: Rewards/Quick guide]]
"""
DOD_GUIDE = """==Coin of the Realm==
{{Main|Dimension of Disaster: Coin of the Realm/Quick guide}}
{| class="wikitable"
| [[Dimension of Disaster: Coin of the Realm/Quick guide|Guide]]
|}
==Demon Slayer==
{{Main|Dimension of Disaster: Demon Slayer/Quick guide}}
==Defender of Varrock==
{{Main|Dimension of Disaster: Defender of Varrock/Quick guide}}
"""
MAGIC_GUIDE = """==Skelly by Everlight==
{{:That Old Black Magic: Skelly by Everlight/Quick guide}}
==Flag Fall==
{{:That Old Black Magic: Flag Fall/Quick guide}}
"""
CHECKLIST = "==Start==\n{{Checklist|\n* Talk to the [[Cook]].\n* Bake a cake.\n}}"
COOK = f"{RFD}: Another Cook's Quest"
COIN = f"{DOD}: Coin of the Realm"


def parse(quest: str, text: str) -> QuickGuide:
    return parse_quick_guide(None, PageSource(f"{quest}/Quick guide", 1, 1, text))


@pytest.fixture
def wiki(clock: FakeClock, upstream: FakeUpstream) -> FakeWiki:
    """With the hubs on it, and a guide for one subquest of each."""
    wiki = FakeWiki(clock)
    wiki.pages |= {
        f"{RFD}/Quick guide": (10, RFD_GUIDE),
        f"{DOD}/Quick guide": (11, DOD_GUIDE),
        f"{COOK}/Quick guide": (12, CHECKLIST),
        f"{COIN}/Quick guide": (13, CHECKLIST),
    }
    upstream.handlers["runescape.wiki"] = wiki.answer
    return wiki


@pytest.fixture
def player(client: Client, wiki: FakeWiki) -> Client:
    return client.add_account("Iron A", "ironman")


def launch(player: Client, quest: str, status: int = 201, **body: Any) -> Any:
    return player.post("/quests/launch", status, quest=quest, **body)


# ------------------------------------------------------------------- reading


@pytest.mark.parametrize(
    ("quest", "text", "titles"),
    [
        (
            RFD,
            RFD_GUIDE,
            ["Another Cook's Quest", "Freeing the Mountain Dwarf", "Freeing Evil Dave"],
        ),
        (DOD, DOD_GUIDE, ["Coin of the Realm", "Demon Slayer", "Defender of Varrock"]),
        (MAGIC, MAGIC_GUIDE, ["Skelly by Everlight", "Flag Fall"]),
    ],
)
def test_subquests_are_found_once_and_in_order(quest: str, text: str, titles: list[str]) -> None:
    guide = parse(quest, text)
    assert guide.is_hub
    assert [part.title for part in guide.subquests] == titles
    assert [part.page for part in guide.subquests] == [f"{quest}: {title}" for title in titles]


def test_a_subquest_has_the_address_of_its_own_page() -> None:
    first = parse(RFD, RFD_GUIDE).subquests[0]
    assert first.url == ("https://runescape.wiki/w/Recipe_for_Disaster:_Another_Cook's_Quest")


def test_subquests_need_not_be_named_after_the_quest() -> None:
    guide = parse("Two parts", "==Parts==\n* [[One/Quick guide]]\n* [[Two/Quick guide|2]]")
    assert [(part.title, part.page) for part in guide.subquests] == [("One", "One"), ("Two", "Two")]


@pytest.mark.parametrize(
    "text",
    [
        f"{CHECKLIST}\n==Next==\n[[Dragon Slayer/Quick guide]]",  # has steps of its own
        "==Parts==\n[[Cook's Assistant]] and {{QuestIcon|Demon Slayer}}",  # no guides
        "==Parts==\n[[Quest/Quick guide]]",  # itself
        "==Parts==\n{{Main|<b>One</b>/Quick guide}} {{Main|/Quick guide}}",  # not page names
        "==Overview==\n[[Demon Slayer/Quick guide]]",  # needed before it, not part of it
    ],
)
def test_other_guides_have_no_subquests(text: str) -> None:
    guide = parse("Quest", text)
    assert guide.subquests == []
    assert not guide.is_hub


# ----------------------------------------------------------------- launching


def test_launching_a_hub_offers_its_subquests_instead(player: Client, wiki: FakeWiki) -> None:
    offered = launch(player, DOD, 200)
    assert offered["quest_page"] == DOD
    assert offered["url"] == "https://runescape.wiki/w/Dimension_of_Disaster"
    assert offered["subquests"][0] == {
        "title": "Coin of the Realm",
        "page": COIN,
        "url": "https://runescape.wiki/w/Dimension_of_Disaster:_Coin_of_the_Realm",
    }
    assert player.get("/runs") == []

    asked = len(wiki.queries)
    assert launch(player, DOD, 200) == offered
    assert len(wiki.queries) == asked  # saved, like any other guide


@pytest.mark.parametrize(("hub", "subquest"), [(RFD, COOK), (DOD, COIN)])
def test_a_subquest_is_a_run_like_any_other(player: Client, hub: str, subquest: str) -> None:
    offered = launch(player, hub, 200)["subquests"]
    assert subquest in [part["page"] for part in offered]
    run = launch(player, subquest)
    assert (run["title"], run["steps_total"]) == (subquest, 2)
    step = run["steps"][0]
    run = player.put(
        f"/runs/{run['id']}/steps/{step['id']}", checked=True, expected_version=run["version"]
    )
    assert [step["checked"] for step in run["steps"]] == [True, False]
    assert [r["id"] for r in player.get("/runs")] == [run["id"]]


def test_what_to_bring_names_the_subquests_too(player: Client) -> None:
    prep = player.get("/quests/prep", quest=RFD)
    assert prep["subquests"][0]["title"] == "Another Cook's Quest"
    assert player.get("/quests/prep", quest=COOK)["subquests"] == []


def test_a_hub_is_no_detour_but_its_subquest_is(player: Client) -> None:
    parent = launch(player, "Chef's Assistant")
    detour = {"parent_run_id": parent["id"], "expected_version": parent["version"]}
    launch(player, RFD, 200, **detour)
    assert player.get(f"/runs/{parent['id']}") == parent
    assert launch(player, COOK, **detour)["parent_run_id"] == parent["id"]


def test_removed_subquests_are_neither_offered_nor_started(player: Client) -> None:
    services = player.http.app.state.services
    with services.knowledge.write() as conn:
        conn.execute(
            "INSERT INTO quests (page_name, name, removal_date, source_hash)"
            " VALUES (?, ?, '1 May 2020', '')",
            (COIN, COIN),
        )
    offered = launch(player, DOD, 200)["subquests"]
    assert [part["title"] for part in offered] == ["Demon Slayer", "Defender of Varrock"]
    assert "removed from the game" in launch(player, COIN, 404)["error"]["message"]


# ------------------------------------------------------------- keeping up to date


def saved(db: Database, quest: str) -> QuickGuide:
    with db.read() as conn:
        found = load_guide(conn, quest)
    assert found
    return found[0]


def test_a_checklist_is_not_given_up_for_links(player: Client, wiki: FakeWiki) -> None:
    """More likely a mistake on the wiki than a quest that fell apart."""
    run = launch(player, COOK)
    wiki.pages[f"{COOK}/Quick guide"] = (99, DOD_GUIDE)
    refused = player.post(
        f"/quests/runs/{run['id']}/refresh-guide", 404, expected_version=run["version"]
    )
    assert "no checklist" in refused["error"]["message"]
    assert player.get(f"/runs/{run['id']}") == run
    assert launch(player, COOK)["steps_total"] == 2


async def test_hubs_follow_the_wiki_and_checklists_stay(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    for quest in (DOD, COOK):
        await sync.fetch_guide(quest)
    await sync.run_incremental()
    clock.advance(hours=1)
    shorter = DOD_GUIDE.partition("==Defender of Varrock==")[0]
    wiki.pages[f"{DOD}/Quick guide"] = (90, shorter)
    wiki.pages[f"{COOK}/Quick guide"] = (91, DOD_GUIDE)
    for rcid, quest in enumerate((DOD, COOK), start=5):
        wiki.change(rcid, f"{quest}/Quick guide")

    report = await sync.run_incremental()

    assert report.guides_refreshed == [DOD]
    titles = [part.title for part in saved(knowledge, DOD).subquests]
    assert titles == ["Coin of the Realm", "Demon Slayer"]
    assert len(saved(knowledge, COOK).steps) == 2
    assert any(COOK in warning for warning in report.warnings)


def test_a_guide_with_neither_is_not_saved(knowledge: Database, clock: FakeClock) -> None:
    empty = parse("Quest", "==Parts==\nNothing")
    with pytest.raises(ValueError, match="without steps"), knowledge.write() as conn:
        save_guide(conn, empty, origin="test", fetched_at=clock())


# ------------------------------------------------------- pages that lead to the whole quest


@pytest.fixture
def merged(wiki: FakeWiki) -> FakeWiki:
    """The page about the subquest has become a section of the one about all of them."""
    wiki.pages[DOD] = (20, "{{Quest details|requirements=* {{Skillreq|Cooking|99}}}}\nAll of it.")
    wiki.redirects[COIN] = DOD
    return wiki


def test_a_subquest_stays_itself_if_its_page_leads_to_the_whole(
    player: Client, merged: FakeWiki, clock: FakeClock
) -> None:
    services = player.http.app.state.services
    offered = launch(player, DOD, 200)
    run = launch(player, COIN)
    assert (run["title"], run["target_entity"]) == (COIN, COIN)
    prep = player.get("/quests/prep", quest=COIN)
    assert (prep["quest_page"], prep["guide_title"]) == (COIN, f"{COIN}/Quick guide")
    assert not any("Cooking" in need["label"] for need in prep["requirements"])  # of the whole
    assert launch(player, DOD, 200) == offered
    refresh = f"/quests/runs/{run['id']}/refresh-guide"
    player.post(refresh, 200, expected_version=run["version"])
    assert launch(player, DOD, 200) == offered
    assert saved(services.knowledge, COIN).is_usable

    assert player.http.portal
    assert player.http.portal.call(services.sync.run_incremental).status == "ok"
    for rcid, title in enumerate((COIN, f"{COIN}/Quick guide", DOD, f"{DOD}/Quick guide"), 1):
        clock.advance(hours=1)
        revid, text = merged.pages.get(title, (0, ""))
        merged.pages[title] = (revid + 100, text)
        merged.change(rcid, title)
        report = player.http.portal.call(services.sync.run_incremental)
        assert (report.status, report.warnings, report.removed) == ("ok", [], [])

        assert launch(player, DOD, 200) == offered
        assert player.get("/quests/guide", quest=COIN)["quest_page"] == COIN
        assert [(r["id"], r["title"]) for r in player.get("/runs")] == [(run["id"], COIN)]
    clock.advance(days=8)  # everything is read again
    assert player.http.portal.call(services.sync.run_incremental).status == "ok"
    assert launch(player, DOD, 200) == offered
    assert launch(player, COIN)["title"] == COIN
    with services.knowledge.read() as conn:
        assert not conn.execute("SELECT 1 FROM entity_aliases WHERE source = 'redirect'").fetchall()


async def test_a_sync_keeps_a_subquest_whose_page_is_merged_later(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    wiki.pages[COIN] = (20, "{{Quest details|start=[[Varrock]]}}")
    for quest in (DOD, COIN):
        await sync.fetch_guide(quest)
    assert saved(knowledge, COIN).requirements.start == "Varrock"
    await sync.run_incremental()

    clock.advance(hours=1)
    wiki.pages[DOD] = (21, "{{Quest details|start=[[Falador]]}}")
    wiki.redirects[COIN] = DOD
    wiki.change(5, COIN)
    report = await sync.run_incremental()
    assert (report.guides_refreshed, report.removed) == ([COIN], [])
    assert saved(knowledge, DOD).is_hub
    merged = saved(knowledge, COIN)
    assert (merged.quest_page, merged.overview_page, len(merged.steps)) == (COIN, DOD, 2)
    assert merged.requirements.start == ""

    # And if it gets a page of its own again, what that says is used again.
    clock.advance(hours=1)
    del wiki.redirects[COIN]
    wiki.change(6, COIN)
    assert (await sync.run_incremental()).guides_refreshed == [COIN]
    assert saved(knowledge, COIN).requirements.start == "Varrock"


async def test_where_both_pages_lead_to_the_same_quest_it_is_that_one(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki
) -> None:
    wiki.pages[COIN] = (20, "")
    wiki.redirects |= {"The Coin": COIN, "The Coin/Quick guide": f"{COIN}/Quick guide"}
    assert (await sync.fetch_guide("The Coin")).quest_page == COIN
    with knowledge.read() as conn:
        (alias,) = conn.execute("SELECT * FROM entity_aliases WHERE source = 'redirect'").fetchall()
    assert (alias["alias"], alias["page_name"]) == ("The Coin", COIN)


async def test_a_guide_found_elsewhere_is_still_for_the_quest_that_was_asked_for(
    sync: WikiSync, wiki: FakeWiki
) -> None:
    wiki.pages[DOD] = (20, "")
    wiki.redirects |= {
        f"{DOD}/Quick guide": f"{COIN}/Quick guide",
        DOD.lower(): DOD,
        f"{DOD.lower()}/Quick guide": f"{COIN}/Quick guide",
    }
    for asked in (DOD, DOD.lower()):
        guide = await sync.fetch_guide(asked)
        assert (guide.quest_page, guide.guide_title) == (DOD, f"{COIN}/Quick guide")
