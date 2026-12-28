"""Browsing quests: which ones there are, what a character can do, and in what order."""

import json
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any

import httpx
import pytest

from rs3_workbench.adapters.quest_order import QuestOrder, QuestOrderEntry
from rs3_workbench.db.connection import Database
from rs3_workbench.db.guides import load_guide
from rs3_workbench.db.knowledge import replace_bucket
from rs3_workbench.db.quest_order import save_quest_order
from rs3_workbench.sync.incremental import SyncReport
from tests.fakes import (
    START,
    Client,
    FakeClock,
    FakeUpstream,
    FakeWiki,
    ScriptedModel,
    player_payload,
    serve_players,
)

READY = {"status": "NOT_STARTED", "eligible": True}
LOCKED = {"status": "NOT_STARTED", "eligible": False}
STARTED = {"status": "STARTED", "eligible": True}
DONE = {"status": "COMPLETED", "eligible": True}


def quest(page: str, number: int | None = None, **extra: Any) -> dict[str, Any]:
    return {
        "page_name": page,
        "name": page,
        "id": number,
        "is_members_only": True,
        "official_series": "None",
        "quest_type": "quest",
        **extra,
    }


# Shaped like the wiki's rows, down to where its names and Jagex's differ.
CATALOGUE = [
    quest("Demon Slayer", 10, is_members_only=False, official_difficulty="Novice",
          release_date="28 January 2013", official_timeline="Pathfinder"),
    quest("Demon Slayer (historical)", 11, name="Demon Slayer", official_difficulty="Special",
          removal_date="28 January 2013"),
    quest("Unstable Foundations", 131, removal_date="26 May 2011"),
    quest("Father and Son (miniquest)", 20, quest_type="miniquest",
          official_difficulty="Experienced", official_timeline="None"),
    quest("Recipe for Disaster: Freeing Evil Dave", 30, quest_type="subquest",
          subquest_of="Recipe for Disaster", official_difficulty="Master",
          release_date="15 March 2006", official_timeline="Champion"),
    quest("Raksha, the Shadow Colossus (quest)", 40, name="Raksha, the Shadow Colossus",
          official_series="The Elder God Wars", official_nth_in_series="10",
          official_difficulty="Grandmaster", official_timeline="Mythic"),
    quest("City of Senntisten", 41, official_series="The Elder God Wars",
          official_nth_in_series="2", start_area="Senntisten", official_timeline="Mythic"),
    # Under its real id. Its guide, with the skills it needs, is among the golden fixtures.
    quest("Plague's End", 222, official_series="Elf (Prifddinas)",
          official_difficulty="Grandmaster", official_timeline="Legendary",
          release_date="22 September 2014"),
]  # fmt: skip
ORDER = [
    ("Demon Slayer", 3, "Use the XP lamps on Defence"),
    ("Recipe for Disaster: Freeing Evil Dave", 1, ""),
    ("Plague's End", 2, ""),
    ("City of Senntisten", 1, ""),
    ("Raksha, the Shadow Colossus (quest)", None, ""),
]


def publish(knowledge: Database) -> None:
    order = QuestOrder(
        page_name="P",
        page_id=1,
        revid=1,
        content_hash="",
        entries=[
            QuestOrderEntry(rank=rank, quest_page=page, length="Short", qp=qp, note=note)
            for rank, (page, qp, note) in enumerate(ORDER, start=1)
        ],
    )
    with knowledge.write() as conn:
        replace_bucket(conn, "infobox_quest", CATALOGUE)
        save_quest_order(conn, order, origin="wiki", fetched_at=START)


@pytest.fixture
def client(client: Client) -> Iterator[Client]:
    publish(client.http.app.state.services.knowledge)  # type: ignore[attr-defined]
    return client


Play = Callable[..., Client]


@pytest.fixture
def play(client: Client, upstream: FakeUpstream) -> Play:
    """A character that has been synced with these quests and skills."""

    def make(
        quests: dict[tuple[int, str], dict[str, Any]],
        mode: str = "main",
        *,
        skills: dict[str, int] | None = None,
        is_members: bool = True,
    ) -> Client:
        payload = player_payload(skills)
        payload["quests"] = {
            str(number): {"title": title, "qp": 1, **progress}
            for (number, title), progress in quests.items()
        }
        serve_players(upstream, {"Zed": payload})
        player = client.add_account("Zed", mode, is_members=is_members)
        player.post(f"/accounts/{player.account_id}/sync")
        return player

    return make


def names(quests: list[dict[str, Any]]) -> list[str]:
    return [quest["name"] for quest in quests]


def named(player: Client, name: str) -> dict[str, Any]:
    (found,) = [quest for quest in player.get("/quests") if quest["name"] == name]
    return found


# -------------------------------------------------------------------- which quests there are


def test_a_summary_has_everything_the_wiki_says(client: Client) -> None:
    player = client.add_account("Main A")
    slayer = named(player, "Demon Slayer")
    assert slayer == {
        "name": "Demon Slayer",
        "page": "Demon Slayer",
        "quest_id": 10,
        "quest_type": "quest",
        "subquest_of": None,
        "difficulty": "Novice",
        "series": None,  # not "None"
        "nth_in_series": None,
        "start_area": None,
        "official_age": None,
        "official_timeline": "Pathfinder",
        "release_date": "28 January 2013",
        "is_members": False,
        "has_guide": False,
        "length": "Short",
        "qp": 3,
        "optimal_rank": 1,
        "optimal_note": "Use the XP lamps on Defence",
        "progress": None,
        "eligible": None,
        "eligibility_source": "unknown",
        "locked_reasons": [],
    }
    assert named(player, "Father and Son (miniquest)")["official_timeline"] is None
    assert named(player, "Plague's End")["has_guide"] is True


def test_removed_quests_are_gone_even_if_jagex_lists_them(play: Play) -> None:
    player = play(
        {
            (131, "Unstable Foundations"): DONE,
            (11, "Demon Slayer"): DONE,  # the old one, which shares its name
            (10, "Demon Slayer"): READY,
        }
    )
    quests = player.get("/quests")
    assert "Unstable Foundations" not in names(quests)
    assert names(quests).count("Demon Slayer") == 1
    slayer = named(player, "Demon Slayer")
    assert (slayer["page"], slayer["progress"]) == ("Demon Slayer", "NOT_STARTED")


OLD, NEW = (11, "Demon Slayer"), (10, "Demon Slayer")


@pytest.mark.parametrize(
    ("listed", "expected"),
    [
        ([(NEW, READY), (OLD, DONE)], "NOT_STARTED"),
        ([(OLD, DONE), (NEW, READY)], "NOT_STARTED"),
        ([(NEW, STARTED), (OLD, DONE)], "STARTED"),
        ([(OLD, DONE)], None),
    ],
)
def test_a_removed_quest_says_nothing_about_its_replacement(
    play: Play, listed: list[Any], expected: str | None
) -> None:
    player = play(dict(listed))
    slayer = named(player, "Demon Slayer")
    assert (slayer["quest_id"], slayer["progress"]) == (10, expected)
    # Nor to what goes by the title alone, such as recipes, teleports and preparation.
    accounts = player.http.app.state.services.accounts  # type: ignore[attr-defined]
    progress = accounts.context(player.account_id).account.quest("Demon Slayer")
    assert (progress and progress.status) == expected


def test_both_quests_of_one_title_are_stored(play: Play) -> None:
    """Which of them is the current one may only become known later."""
    player = play({OLD: DONE, NEW: READY})
    (account,) = player.get("/accounts")
    assert {quest["quest_id"] for quest in account["quests"].values()} == {10, 11}


@pytest.mark.parametrize(
    ("number", "expected"), [(10, "COMPLETED"), (11, None), (999, "COMPLETED")]
)
def test_progress_stored_by_title_still_counts(
    play: Play, number: int, expected: str | None
) -> None:
    """As saved before quests were kept by id, when the last of one title won."""
    player = play({})
    old = {"quest_id": number, "title": "Demon Slayer", "status": "COMPLETED", "eligible": True}
    services = player.http.app.state.services  # type: ignore[attr-defined]
    with services.workspace.write() as conn:
        conn.execute("UPDATE accounts SET quests_json = ?", (json.dumps({"Demon Slayer": old}),))
    assert named(player, "Demon Slayer")["progress"] == expected
    progress = services.accounts.context(player.account_id).account.quest("Demon Slayer")
    assert (progress and progress.status) == expected


def remove(player: Client, page: str) -> None:
    knowledge = player.http.app.state.services.knowledge  # type: ignore[attr-defined]
    with knowledge.write() as conn:
        conn.execute(
            "UPDATE quests SET removal_date = '1 December 2026' WHERE page_name = ?", (page,)
        )


def ask(player: Client, question: str) -> list[dict[str, Any]]:
    return player.post("/ask", question=question)["evidence"]


def test_the_saved_guide_of_a_removed_quest_is_no_evidence(client: Client) -> None:
    player = client.add_account("Main A")
    question = "What do I need for Plague's End?"
    assert [card["title"] for card in ask(player, question)] == ["Quest: Plague's End"]
    remove(player, "Plague's End")
    assert ask(player, question) == []


def test_nor_can_the_model_look_it_up(player: Client, model: ScriptedModel) -> None:
    publish(player.http.app.state.services.knowledge)  # type: ignore[attr-defined]
    remove(player, "Plague's End")
    model.calls(
        ("get_quest_requirements", {"quest": "Plague's End"}),
        ("search_names", {"query": "Plague's End"}),
    )
    model.says("I don't know.")
    assert ask(player, "Tell me about it") == []
    assert len(model.tool_results()) == 2
    assert not any("Agility" in result or "guide" in result for result in model.tool_results())


def test_a_removed_quest_cant_be_launched(client: Client, upstream: FakeUpstream) -> None:
    player = client.add_account("Main A")
    run = player.post("/quests/launch", 201, quest="Plague's End")
    remove(player, "Plague's End")
    asked = len(upstream.requests)
    for page in (
        "Plague's End",
        "plague's end",
        "Plague's End/Quick guide",
        "Unstable Foundations",
    ):
        refused = player.post("/quests/launch", 404, quest=page)
        assert "removed from the game" in refused["error"]["message"]
    player.get("/quests/guide", 404, quest="Plague's End")
    player.get("/quests/prep", 404, quest="Plague's End")
    assert len(upstream.requests) == asked  # nor is the wiki troubled for it

    # What was begun before then stays as it was, but isn't brought up to date.
    path = f"/quests/runs/{run['id']}"
    assert player.get(f"/runs/{run['id']}") == run
    assert player.get(f"{path}/prep")["quest_page"] == "Plague's End"
    player.post(f"{path}/refresh-guide", 404, expected_version=run["version"])
    assert player.get(f"/runs/{run['id']}") == run


def test_a_removed_quest_cant_be_launched_by_a_redirect(
    client: Client, upstream: FakeUpstream
) -> None:
    def wiki(request: httpx.Request) -> httpx.Response:
        asked = request.url.params["titles"].split("|")
        moved = {title: title.replace("Shaky", "Unstable") for title in asked}
        revision = {"revid": 5, "slots": {"main": {"content": "==A==\n{{Checklist|\n* Step.\n}}"}}}
        query = {
            "redirects": [{"from": old, "to": new} for old, new in moved.items()],
            "pages": [{"title": t, "pageid": 1, "revisions": [revision]} for t in moved.values()],
        }
        return httpx.Response(200, json={"query": query})

    upstream.handlers["runescape.wiki"] = wiki
    player = client.add_account("Main A")
    refused = player.post("/quests/launch", 404, quest="Shaky Foundations")
    assert refused["error"]["message"] == "Unstable Foundations was removed from the game"
    assert player.get("/runs") == []
    knowledge = client.http.app.state.services.knowledge  # type: ignore[attr-defined]
    with knowledge.read() as conn:
        assert load_guide(conn, "Unstable Foundations") is None


STEPS = "==A==\n{{Checklist|\n* Step.\n}}"
GONE = "Unstable Foundations"
SHAKY = "Shaky Foundations"


@pytest.fixture
def shaky(clock: FakeClock, upstream: FakeUpstream) -> FakeWiki:
    """Has a quest with a page and a guide of its own."""
    wiki = FakeWiki(clock)
    wiki.pages |= {
        SHAKY: (5, "Not the same quest."),
        f"{SHAKY}/Quick guide": (6, STEPS),
        f"{GONE}/Quick guide": (7, STEPS),
    }
    upstream.handlers["runescape.wiki"] = wiki.answer
    return wiki


def saved_quests(player: Client) -> set[str]:
    knowledge = player.http.app.state.services.knowledge  # type: ignore[attr-defined]
    with knowledge.read() as conn:
        return {row["quest_page"] for row in conn.execute("SELECT * FROM quest_quick_guides")}


@pytest.mark.parametrize("redirected", [f"{SHAKY}/Quick guide", SHAKY])
def test_nor_when_only_one_of_its_pages_leads_to_a_removed_quest(
    client: Client, shaky: FakeWiki, redirected: str
) -> None:
    shaky.pages[GONE] = (8, "Removed.")
    shaky.redirects[redirected] = redirected.replace(SHAKY, GONE)
    player = client.add_account("Main A")
    before = saved_quests(player)
    for path in ("launch", "launch", "guide", "prep"):
        refused = (
            player.post("/quests/launch", 404, quest=SHAKY)
            if path == "launch"
            else player.get(f"/quests/{path}", 404, quest=SHAKY)
        )
        assert refused["error"]["message"] == f"{GONE} was removed from the game"
    assert player.get("/runs") == []
    assert saved_quests(player) == before


@pytest.mark.parametrize("redirected", ["Third Age/Quick guide", "Third Age"])
def test_a_saved_guide_is_refused_once_either_of_its_pages_is_of_a_removed_quest(
    client: Client, shaky: FakeWiki, redirected: str
) -> None:
    other = "Replaced since"
    shaky.pages |= {
        "Third Age": (1, ""),
        "Third Age/Quick guide": (2, STEPS),
        other: (3, ""),
        f"{other}/Quick guide": (4, STEPS),
    }
    shaky.redirects[redirected] = redirected.replace("Third Age", other)
    player = client.add_account("Main A")
    run = player.post("/quests/launch", 201, quest="Third Age")
    assert run["title"] == "Third Age"
    knowledge = client.http.app.state.services.knowledge  # type: ignore[attr-defined]
    with knowledge.write() as conn:
        replace_bucket(
            conn, "infobox_quest", [*CATALOGUE, quest(other, 999, removal_date="1 May 2026")]
        )
    player.post("/quests/launch", 404, quest="Third Age")
    shaky.fail_when = "titles"  # nor does it take the wiki to know
    refused = player.post("/quests/launch", 404, quest="Third Age")
    assert refused["error"]["message"] == f"{other} was removed from the game"
    assert [r["id"] for r in player.get("/runs")] == [run["id"]]


def sync_wiki(client: Client) -> SyncReport:
    assert client.http.portal
    sync = client.http.app.state.services.sync  # type: ignore[attr-defined]
    report: SyncReport = client.http.portal.call(sync.run_incremental)
    assert (report.status, report.error) == ("ok", None)
    return report


def lead_to(wiki: FakeWiki, title: str, quest: str) -> None:
    """Make a redirect of one of the pages about ``SHAKY``."""
    wiki.pages.setdefault(quest, (80, "About it."))
    wiki.pages.setdefault(f"{quest}/Quick guide", (81, STEPS))
    wiki.redirects[title] = title.replace(SHAKY, quest)
    wiki.change(len(wiki.changes) + 1, title)


WITHDRAWN = "==Retired==\nThis guide has been withdrawn."
HUB = "==Parts==\n* [[One/Quick guide]]\n* [[Two/Quick guide]]"


# By the changes of the last hour, or by looking at everything after a long time without a sync.
@pytest.mark.parametrize("away", [timedelta(hours=1), timedelta(days=45)])
@pytest.mark.parametrize(
    ("redirected", "guide"),
    [
        (SHAKY, STEPS),
        (f"{SHAKY}/Quick guide", STEPS),
        (f"{SHAKY}/Quick guide", WITHDRAWN),
        (f"{SHAKY}/Quick guide", HUB),
    ],
)
def test_a_sync_drops_a_guide_that_has_come_to_lead_to_a_removed_quest(
    client: Client,
    shaky: FakeWiki,
    clock: FakeClock,
    redirected: str,
    guide: str,
    away: timedelta,
) -> None:
    player = client.add_account("Main A")
    player.post("/quests/launch", 201, quest=SHAKY)
    sync_wiki(client)
    clock.advance(seconds=away.total_seconds())
    shaky.pages[f"{GONE}/Quick guide"] = (9, guide)
    lead_to(shaky, redirected, GONE)

    report = sync_wiki(client)

    assert SHAKY in report.removed
    assert SHAKY not in report.guides_refreshed
    assert not any(SHAKY in warning for warning in report.warnings)  # it wasn't kept
    assert SHAKY not in saved_quests(player)
    player.post("/quests/launch", 404, quest=SHAKY)
    assert len(player.get("/runs")) == 1


@pytest.mark.parametrize("away", [timedelta(hours=1), timedelta(days=45)])
@pytest.mark.parametrize("title", [f"{SHAKY}/Quick guide", SHAKY])
def test_a_sync_notices_when_a_redirect_is_changed(
    client: Client, shaky: FakeWiki, clock: FakeClock, title: str, away: timedelta
) -> None:
    lead_to(shaky, title, "Another quest")
    player = client.add_account("Main A")
    player.post("/quests/launch", 201, quest=SHAKY)
    sync_wiki(client)
    clock.advance(seconds=away.total_seconds())
    lead_to(shaky, title, GONE)
    assert SHAKY in sync_wiki(client).removed
    player.post("/quests/launch", 404, quest=SHAKY)
    assert len(player.get("/runs")) == 1


@pytest.mark.parametrize("away", [timedelta(hours=1), timedelta(days=45)])
def test_a_sync_notices_a_page_that_wasnt_there_before(
    client: Client, shaky: FakeWiki, clock: FakeClock, away: timedelta
) -> None:
    del shaky.pages[SHAKY]
    player = client.add_account("Main A")
    player.post("/quests/launch", 201, quest=SHAKY)
    sync_wiki(client)
    clock.advance(seconds=away.total_seconds())
    lead_to(shaky, SHAKY, GONE)
    assert SHAKY in sync_wiki(client).removed
    player.post("/quests/launch", 404, quest=SHAKY)
    assert len(player.get("/runs")) == 1


def test_a_sync_notices_an_edit_of_the_guide_that_a_redirect_leads_to(
    client: Client, shaky: FakeWiki, clock: FakeClock
) -> None:
    lead_to(shaky, f"{SHAKY}/Quick guide", "Another quest")
    player = client.add_account("Main A")
    player.post("/quests/launch", 201, quest=SHAKY)
    sync_wiki(client)
    clock.advance(hours=1)
    shaky.pages["Another quest/Quick guide"] = (99, STEPS.replace("* Step.", "* One.\n* Two."))
    shaky.change(50, "Another quest/Quick guide")
    assert sync_wiki(client).guides_refreshed == [SHAKY]
    assert len(player.get("/quests/guide", quest=SHAKY)["steps"]) == 2


@pytest.mark.parametrize("guide", [WITHDRAWN, HUB])
def test_a_checklist_that_was_kept_goes_once_what_replaced_it_is_removed(
    client: Client, shaky: FakeWiki, clock: FakeClock, guide: str
) -> None:
    player = client.add_account("Main A")
    player.post("/quests/launch", 201, quest=SHAKY)
    sync_wiki(client)
    clock.advance(hours=1)
    shaky.pages["Another quest/Quick guide"] = (99, guide)
    lead_to(shaky, f"{SHAKY}/Quick guide", "Another quest")
    assert any(SHAKY in warning for warning in sync_wiki(client).warnings)
    assert player.post("/quests/launch", 201, quest=SHAKY)["steps_total"] == 1

    remove_another(client)
    refused = player.post("/quests/launch", 404, quest=SHAKY)
    assert refused["error"]["message"] == "Another quest was removed from the game"
    assert len(player.get("/runs")) == 2


@pytest.mark.parametrize("guide", [STEPS, WITHDRAWN])
def test_a_saved_guide_is_no_longer_used_once_a_refresh_was_refused(
    client: Client, shaky: FakeWiki, guide: str
) -> None:
    player = client.add_account("Main A")
    run = player.post("/quests/launch", 201, quest=SHAKY)
    shaky.pages[f"{GONE}/Quick guide"] = (9, guide)
    lead_to(shaky, f"{SHAKY}/Quick guide", GONE)
    refused = refresh(player, run, 404)
    assert refused["error"]["message"] == f"{GONE} was removed from the game"
    player.post("/quests/launch", 404, quest=SHAKY)
    assert [r["id"] for r in player.get("/runs")] == [run["id"]]


def remove_another(client: Client) -> None:
    knowledge = client.http.app.state.services.knowledge  # type: ignore[attr-defined]
    gone = quest("Another quest", 999, removal_date="1 December 2026")
    with knowledge.write() as conn:
        replace_bucket(conn, "infobox_quest", [*CATALOGUE, gone])


def refresh(player: Client, run: dict[str, Any], status: int) -> Any:
    path = f"/quests/runs/{run['id']}/refresh-guide"
    return player.post(path, status, expected_version=run["version"])


@pytest.mark.parametrize("guide", [WITHDRAWN, HUB])
def test_a_checklist_kept_by_a_refresh_goes_once_what_replaced_it_is_removed(
    client: Client, shaky: FakeWiki, guide: str
) -> None:
    player = client.add_account("Main A")
    run = player.post("/quests/launch", 201, quest=SHAKY)
    shaky.pages["Another quest/Quick guide"] = (99, guide)
    lead_to(shaky, f"{SHAKY}/Quick guide", "Another quest")
    assert "no checklist" in refresh(player, run, 404)["error"]["message"]
    assert player.post("/quests/launch", 201, quest=SHAKY)["steps_total"] == 1

    remove_another(client)
    shaky.fail_when = "titles"  # it is known without the wiki
    refused = player.post("/quests/launch", 404, quest=SHAKY)
    assert refused["error"]["message"] == "Another quest was removed from the game"
    assert len(player.get("/runs")) == 2


def test_a_refresh_notices_a_removed_quest_although_there_is_no_guide_any_more(
    client: Client, shaky: FakeWiki
) -> None:
    player = client.add_account("Main A")
    run = player.post("/quests/launch", 201, quest=SHAKY)
    lead_to(shaky, SHAKY, GONE)
    del shaky.pages[f"{SHAKY}/Quick guide"]
    for offline in (None, "titles"):
        if offline is None:
            refused = refresh(player, run, 404)
            assert refused["error"]["message"] == f"{GONE} was removed from the game"
        shaky.fail_when = offline
        refused = player.post("/quests/launch", 404, quest=SHAKY)
        assert refused["error"]["message"] == f"{GONE} was removed from the game"
    assert [r["id"] for r in player.get("/runs")] == [run["id"]]


def test_a_checklist_outlasts_its_guide_until_its_quest_is_removed(
    client: Client, shaky: FakeWiki
) -> None:
    player = client.add_account("Main A")
    run = player.post("/quests/launch", 201, quest=SHAKY)
    lead_to(shaky, SHAKY, "Another quest")
    source = shaky.pages.pop(f"{SHAKY}/Quick guide")
    assert "no quick guide" in refresh(player, run, 404)["error"]["message"]
    player.post("/quests/launch", 201, quest=SHAKY)
    remove_another(client)
    player.post("/quests/launch", 404, quest=SHAKY)

    # A wiki that can't be reached says nothing about the quest.
    del shaky.redirects[SHAKY]
    shaky.pages[f"{SHAKY}/Quick guide"] = source
    run = player.post("/quests/launch", 201, quest=SHAKY)
    shaky.fail_when = "titles"
    assert refresh(player, run, 502)["error"]["code"] == "upstream_error"
    player.post("/quests/launch", 201, quest=SHAKY)


def test_a_refresh_leaves_no_copy_under_the_name_a_quest_had_before(
    client: Client, shaky: FakeWiki
) -> None:
    player = client.add_account("Main A")
    run = player.post("/quests/launch", 201, quest=SHAKY)
    for title in (SHAKY, f"{SHAKY}/Quick guide"):
        lead_to(shaky, title, "Another quest")
    refresh(player, run, 200)
    assert "Another quest" in saved_quests(player)
    assert SHAKY not in saved_quests(player)
    remove_another(client)
    for name in (SHAKY, "Another quest"):
        refused = player.post("/quests/launch", 404, quest=name)
        assert refused["error"]["message"] == "Another quest was removed from the game"
    assert [r["id"] for r in player.get("/runs")] == [run["id"]]


def test_a_quest_that_is_removed_while_its_guide_is_fetched_is_refused(
    client: Client, shaky: FakeWiki, upstream: FakeUpstream
) -> None:
    """Although both of its pages lead to one that can be played."""
    for title in (SHAKY, f"{SHAKY}/Quick guide"):
        lead_to(shaky, title, "Another quest")
    knowledge = client.http.app.state.services.knowledge  # type: ignore[attr-defined]

    def answer(request: httpx.Request) -> httpx.Response:
        with knowledge.write() as conn:
            gone = quest(SHAKY, 999, removal_date="1 December 2026")
            replace_bucket(conn, "infobox_quest", [*CATALOGUE, gone])
        return shaky.answer(request)

    upstream.handlers["runescape.wiki"] = answer
    player = client.add_account("Main A")
    before = saved_quests(player)
    refused = player.post("/quests/launch", 404, quest=SHAKY)
    assert refused["error"]["message"] == f"{SHAKY} was removed from the game"
    assert player.get("/runs") == []
    assert saved_quests(player) == before
    with knowledge.read() as conn:
        assert not conn.execute(
            "SELECT 1 FROM entity_aliases WHERE alias = ? AND source = 'redirect'", (SHAKY,)
        ).fetchall()


def test_a_page_with_a_current_quest_isnt_removed(client: Client) -> None:
    """A page can describe both the old quest and the one that replaced it."""
    player = client.add_account("Main A")
    knowledge = client.http.app.state.services.knowledge  # type: ignore[attr-defined]
    old = quest("Plague's End", 223, removal_date="1 May 2015")
    with knowledge.write() as conn:
        replace_bucket(conn, "infobox_quest", [*CATALOGUE, old])
    player.post("/quests/launch", 201, quest="Plague's End")


def test_a_removed_quest_isnt_found_by_name(client: Client) -> None:
    resolver = client.http.app.state.services.entities  # type: ignore[attr-defined]
    assert resolver.resolve("Demon Slayer").ref.page_name == "Demon Slayer"
    assert resolver.resolve("Unstable Foundations") is None


def test_quests_are_matched_by_id_then_by_name(play: Play) -> None:
    player = play(
        {
            (20, "Father and Son"): DONE,  # by id: no "(miniquest)"
            (30, "Freeing Evil Dave"): STARTED,  # by id: another name altogether
            (999, "Raksha, the Shadow Colossus"): DONE,  # by name: no such id
            (998, "City of Senntisten"): READY,
            (500, "Brand New Quest"): READY,  # in Jagex's list before it is in ours
        }
    )
    progress = {quest["name"]: quest["progress"] for quest in player.get("/quests")}
    assert progress == {
        "Demon Slayer": None,
        "Recipe for Disaster: Freeing Evil Dave": "STARTED",
        "Plague's End": None,
        "City of Senntisten": "NOT_STARTED",
        "Raksha, the Shadow Colossus": "COMPLETED",
        "Father and Son (miniquest)": "COMPLETED",
        "Brand New Quest": "NOT_STARTED",
        # Not in this catalogue, but its guide is saved.
        "Chef's Assistant": None,
    }


def test_a_jagex_quest_takes_its_page_from_the_order(
    boot: Callable[..., Client], upstream: FakeUpstream
) -> None:
    """Before anything but the order has been saved, that knows the page's exact name."""
    client = boot()
    knowledge = client.http.app.state.services.knowledge  # type: ignore[attr-defined]
    publish(knowledge)
    with knowledge.write() as conn:
        replace_bucket(conn, "infobox_quest", [])
    payload = player_payload(quests={"Raksha, the Shadow Colossus": "COMPLETED"})
    serve_players(upstream, {"Zed": payload})
    player = client.add_account("Zed")
    player.post(f"/accounts/{player.account_id}/sync")
    (raksha,) = player.get("/quests")
    assert raksha["page"] == "Raksha, the Shadow Colossus (quest)"
    assert raksha["optimal_rank"] == 5
    assert raksha["qp"] == 1  # Jagex's, as the order has none


def test_the_whole_catalogue_is_returned(client: Client) -> None:
    knowledge = client.http.app.state.services.knowledge  # type: ignore[attr-defined]
    with knowledge.write() as conn:
        replace_bucket(conn, "infobox_quest", [quest(f"Quest {n}", n) for n in range(368)])
    player = client.add_account("Main A")
    assert len(player.get("/quests", q="Quest ")) == 368
    assert len(player.get("/quests", limit=5)) == 5
    player.get("/quests", 422, limit=0)


# ----------------------------------------------------------------------------- eligibility


def verdict(quest: dict[str, Any]) -> tuple[Any, str, list[str]]:
    return quest["eligible"], quest["eligibility_source"], quest["locked_reasons"]


def test_an_unsynced_character_is_never_told_that_a_quest_is_locked(client: Client) -> None:
    player = client.add_account("Main A")
    assert {str(verdict(q)) for q in player.get("/quests")} == {str((None, "unknown", []))}
    assert {q["progress"] for q in player.get("/quests")} == {None}


def test_membership_is_known_without_a_sync(client: Client) -> None:
    player = client.add_account("Free A", is_members=False)
    assert verdict(named(player, "Plague's End")) == (False, "membership", ["Members only"])
    assert verdict(named(player, "Demon Slayer")) == (None, "unknown", [])


def test_membership_goes_before_everything_else(play: Play) -> None:
    player = play({(222, "Plague's End"): LOCKED}, skills={"agility": 5}, is_members=False)
    assert verdict(named(player, "Plague's End")) == (False, "membership", ["Members only"])


def test_a_saved_guide_says_which_skills_are_missing(play: Play) -> None:
    trained = dict.fromkeys(
        ("agility", "construction", "crafting", "dungeoneering", "herblore"), 75
    ) | dict.fromkeys(("mining", "prayer", "ranged", "summoning", "woodcutting"), 80)
    quests = {(222, "Plague's End"): LOCKED, (41, "City of Senntisten"): LOCKED}
    player = play(quests, skills={**trained, "agility": 62})
    reasons = ["Needs 75 Agility (have 62)"]
    assert verdict(named(player, "Plague's End")) == (False, "guide", reasons)
    # Without a guide there is only Jagex's word for it.
    general = ["Missing prerequisite quests or skills"]
    assert verdict(named(player, "City of Senntisten")) == (False, "jagex", general)


def test_nothing_specific_in_the_guide_leaves_jagexs_word(play: Play) -> None:
    skills = dict.fromkeys(
        ("agility", "construction", "crafting", "dungeoneering", "herblore", "mining", "prayer",
         "ranged", "summoning", "woodcutting"), 99,
    )  # fmt: skip
    player = play({(222, "Plague's End"): LOCKED, (10, "Demon Slayer"): READY}, skills=skills)
    general = ["Missing prerequisite quests or skills"]
    assert verdict(named(player, "Plague's End")) == (False, "jagex", general)
    assert verdict(named(player, "Demon Slayer")) == (True, "jagex", [])


@pytest.mark.parametrize(("mode", "is_locked"), [("main", False), ("ironman", True)])
def test_what_only_ironmen_need_locks_only_them(play: Play, mode: str, is_locked: bool) -> None:
    player = play({(401, "Chef's Assistant"): READY}, mode, skills={"cooking": 35})
    knowledge = player.http.app.state.services.knowledge  # type: ignore[attr-defined]
    with knowledge.write() as conn:  # as if there were no other way than 38 Cooking
        conn.execute(
            "UPDATE quest_quick_guides SET requirements_json = json_set(requirements_json,"
            " '$.other', json('[]')) WHERE quest_page = ?",
            ("Chef's Assistant",),
        )
    expected = (
        (False, "guide", ["Needs 38 Cooking (have 35)"]) if is_locked else (True, "jagex", [])
    )
    assert verdict(named(player, "Chef's Assistant")) == expected


def test_another_way_to_qualify_doesnt_lock_a_quest(play: Play) -> None:
    """ "38 Cooking, or completion of …": nobody has checked the second half."""
    player = play({(401, "Chef's Assistant"): READY}, "ironman", skills={"cooking": 35})
    assert verdict(named(player, "Chef's Assistant")) == (True, "jagex", [])


def test_a_free_player_isnt_told_that_an_unknown_quest_is_ready(play: Play) -> None:
    """Only Jagex knows of it yet, and doesn't say whether it is for members."""
    quests = {(500, "Brand New Quest"): READY, (501, "Other New Quest"): LOCKED}
    free = play(quests, is_members=False)
    assert verdict(named(free, "Brand New Quest")) == (None, "unknown", [])
    general = ["Missing prerequisite quests or skills"]
    assert verdict(named(free, "Other New Quest")) == (False, "jagex", general)
    assert free.get("/quests", eligible_only=True) == []
    facts = next_card(free)["facts"]
    assert not any("Brand New Quest" in fact for fact in facts)
    assert "No other quest is known to be ready to start" in facts


def test_a_member_is(play: Play) -> None:
    player = play({(500, "Brand New Quest"): READY})
    assert verdict(named(player, "Brand New Quest")) == (True, "jagex", [])


def test_a_started_quest_can_still_be_blocked(play: Play) -> None:
    quests = {(41, "City of Senntisten"): STARTED, (10, "Demon Slayer"): STARTED}
    free = play(quests, is_members=False)
    city = named(free, "City of Senntisten")
    assert city["progress"] == "STARTED"
    assert verdict(city) == (False, "membership", ["Members only"])
    assert names(free.get("/quests", eligible_only=True)) == ["Demon Slayer"]
    assert next_card(free)["facts"][:2] == [
        "Already started: Demon Slayer (step 1, Novice, Short, 3 quest points)",
        "Already started, but blocked (Members only): City of Senntisten"
        " (step 4, Short, 1 quest point)",
    ]


def test_a_finished_quest_has_nothing_in_the_way(play: Play) -> None:
    player = play({(222, "Plague's End"): DONE}, skills={"agility": 5})
    assert verdict(named(player, "Plague's End")) == (True, "jagex", [])


def test_preparation_knows_the_quest_by_its_wiki_name(play: Play) -> None:
    player = play({(40, "Raksha, the Shadow Colossus"): READY})
    accounts = player.http.app.state.services.accounts  # type: ignore[attr-defined]
    account = accounts.context(player.account_id).account
    assert account.quest("Raksha, the Shadow Colossus (quest)").eligible is True


# ------------------------------------------------------------------------ sorting and filters

SYNCED = {
    (10, "Demon Slayer"): DONE,
    (30, "Freeing Evil Dave"): READY,
    (222, "Plague's End"): LOCKED,
    (41, "City of Senntisten"): STARTED,
    (20, "Father and Son"): READY,
}
DAVE, SLAYER, PLAGUE = "Recipe for Disaster: Freeing Evil Dave", "Demon Slayer", "Plague's End"
CITY, RAKSHA, FATHER, CHEF = (
    "City of Senntisten",
    "Raksha, the Shadow Colossus",
    "Father and Son (miniquest)",
    "Chef's Assistant",
)


@pytest.mark.parametrize(
    ("sort", "ascending", "without"),
    [
        ("optimal", [SLAYER, DAVE, PLAGUE, CITY, RAKSHA], [CHEF, FATHER]),
        ("status", [CITY, DAVE, FATHER, RAKSHA, CHEF, PLAGUE, SLAYER], []),
        ("name", [CHEF, CITY, SLAYER, FATHER, PLAGUE, RAKSHA, DAVE], []),
        ("difficulty", [SLAYER, CHEF, FATHER, DAVE, PLAGUE, RAKSHA], [CITY]),
        ("series", [PLAGUE, CITY, RAKSHA], [SLAYER, DAVE, CHEF, FATHER]),
        ("timeline", [SLAYER, DAVE, PLAGUE, CITY, RAKSHA], [CHEF, FATHER]),
        ("release", [DAVE, SLAYER, PLAGUE], [CITY, RAKSHA, CHEF, FATHER]),
    ],
)
def test_sort_orders(play: Play, sort: str, ascending: list[str], without: list[str]) -> None:
    player = play(SYNCED)
    assert names(player.get("/quests", sort=sort)) == ascending + without
    # Those that lack what is sorted by stay last, and ties stay in optimal order.
    descending = names(player.get("/quests", sort=sort, order="desc"))
    assert descending[len(ascending) :] == without
    if sort in ("optimal", "name", "series", "release"):
        assert descending[: len(ascending)] == ascending[::-1]


def test_sorting_by_quest_points(play: Play) -> None:
    quests = play(SYNCED).get("/quests", sort="qp")
    points = [quest["qp"] for quest in quests]
    assert points == [1, 1, 1, 2, 3, None, None]


def test_optimal_is_the_default_and_others_are_refused(client: Client) -> None:
    player = client.add_account("Main A")
    assert player.get("/quests") == player.get("/quests", sort="optimal", order="asc")
    player.get("/quests", 422, sort="price")


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"eligible_only": True}, {DAVE, CITY, FATHER}),
        ({"hide_completed": True}, {DAVE, PLAGUE, CITY, RAKSHA, FATHER, CHEF}),
        ({"members": "f2p"}, {SLAYER, CHEF}),
        ({"members": "members"}, {DAVE, PLAGUE, CITY, RAKSHA, FATHER}),
        ({"quest_type": "miniquest"}, {FATHER}),
        ({"quest_type": "subquest"}, {DAVE}),
        ({"q": "elder god"}, {CITY, RAKSHA}),
        ({"q": "senntisten"}, {CITY}),
        ({"q": "plagues"}, {PLAGUE}),
        ({"q": "elder god", "eligible_only": True}, {CITY}),
    ],
)
def test_filters(play: Play, params: dict[str, Any], expected: set[str]) -> None:
    assert set(names(play(SYNCED).get("/quests", **params))) == expected


# --------------------------------------------------------------------- what to do next (Ask)


def next_card(player: Client, question: str = "What quest should I do next?") -> dict[str, Any]:
    cards = player.post("/ask", question=question)["evidence"]
    (card,) = [card for card in cards if card["title"].startswith("Next quests")]
    return card


def test_what_to_do_next_works_without_ai(play: Play) -> None:
    card = next_card(play(SYNCED))
    assert card["facts"] == [
        f"Already started: {CITY} (step 4, Short, 1 quest point)",
        f"Can be started now: {DAVE} (step 2, Master, Short, 1 quest point)",
        f"Can be started now: {FATHER} (Experienced, 1 quest point)",
    ]


def test_what_to_do_next_admits_what_it_doesnt_know(client: Client) -> None:
    free = next_card(client.add_account("Free A", "ironman", is_members=False))
    assert free["facts"][0].startswith(f"First in the order: {SLAYER} (step 1")
    assert not any(PLAGUE in fact for fact in free["facts"])
    assert any("isn't synced" in fact for fact in free["facts"])
    assert any("ironman" in fact for fact in free["facts"])


def test_a_question_about_one_quest_is_about_that_quest(client: Client) -> None:
    answer = client.add_account("Main A").post(
        "/ask", question="Should I do the quest Plague's End next?"
    )
    titles = [card["title"] for card in answer["evidence"]]
    assert "Quest: Plague's End" in titles
    assert not any(title.startswith("Next quests") for title in titles)


def test_the_model_can_ask_for_the_next_quests(player: Client, model: ScriptedModel) -> None:
    model.calls(("suggest_next_quests", {"limit": 2}), ("suggest_next_quests", {"limit": 99}))
    model.says("Start with Cook's Assistant [E1].")
    player.post("/ask", question="I'm bored, now what?")
    good, bad = model.tool_results()
    assert "First in the order: Cook's Assistant (step 3, Novice, Short, 1 quest point)" in good
    assert good.count("First in the order") == 2
    assert "Invalid arguments: limit" in bad
