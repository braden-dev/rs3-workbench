"""P1: a guide is checked before it is saved, and progress is lost only as previewed."""

from collections import Counter
from typing import Any

import httpx
import pytest

from rs3_workbench.db.guides import save_guide
from rs3_workbench.sync.seed import golden_guides
from tests.fakes import START, Client, FakeUpstream

QUEST = "Chef's Assistant"
SECTION = "Start"


class GuideWiki:
    """Serves whatever the quick guide currently says."""

    def __init__(self, upstream: FakeUpstream) -> None:
        self.revid = 1
        self.text = ""
        upstream.handlers["runescape.wiki"] = self.answer

    def says(self, *steps: str) -> None:
        self.write("\n".join([f"=={SECTION}==", "{{Checklist|", *(f"* {s}" for s in steps), "}}"]))

    def write(self, text: str) -> None:
        self.revid += 1
        self.text = text

    def answer(self, request: httpx.Request) -> httpx.Response:
        revision = {"revid": self.revid, "slots": {"main": {"content": self.text}}}
        titles = request.url.params["titles"].split("|")
        pages = [{"title": t, "pageid": 1, "revisions": [revision]} for t in titles]
        return httpx.Response(200, json={"query": {"pages": pages}})


@pytest.fixture
def guide(upstream: FakeUpstream) -> GuideWiki:
    return GuideWiki(upstream)


@pytest.fixture
def quester(client: Client) -> Client:
    return client.add_account("Iron A", "ironman")


def launch(player: Client, status: int = 201, quest: str = "Demon Slayer") -> Any:
    return player.post("/quests/launch", status, quest=quest)


def tick(player: Client, run: dict[str, Any], *positions: int) -> dict[str, Any]:
    for position in positions:
        step = run["steps"][position]["id"]
        run = player.put(
            f"/runs/{run['id']}/steps/{step}", checked=True, expected_version=run["version"]
        )
    return run


def refresh(
    player: Client, run: dict[str, Any], status: int = 200, approval: dict[str, Any] | None = None
) -> Any:
    return player.post(
        f"/quests/runs/{run['id']}/refresh-guide",
        status,
        expected_version=run["version"],
        approval=approval,
    )


# ------------------------------------------------------------------- saving


def test_an_unreadable_guide_is_refused_every_time(quester: Client, guide: GuideWiki) -> None:
    guide.write("A layout nobody has seen before")
    for _ in range(2):  # the second attempt used to find an empty guide in the cache
        assert "no checklist" in launch(quester, 404)["error"]["message"]
    assert quester.get("/runs") == []
    guide.says("Talk to Gypsy Aris.")
    assert launch(quester)["steps_total"] == 1


def test_an_unreadable_revision_keeps_the_last_good_copy(quester: Client, guide: GuideWiki) -> None:
    run = tick(quester, launch(quester, quest=QUEST), 0)
    guide.write("Vandalised")
    refresh(quester, run, 404)
    assert quester.get(f"/runs/{run['id']}") == run
    # Another character still gets the saved one.
    other = quester.add_account("Other A")
    assert launch(other, quest=QUEST)["steps_total"] == run["steps_total"]


def test_the_cache_itself_refuses_a_guide_without_steps(client: Client) -> None:
    empty = golden_guides()[0].model_copy(update={"steps": []})
    services = client.http.app.state.services
    with services.knowledge.read() as conn:
        held = conn.execute("SELECT count(*) FROM quest_quick_guides").fetchone()[0]
    with pytest.raises(ValueError, match="steps"), services.knowledge.write() as conn:
        save_guide(conn, empty, origin="wiki", fetched_at=START)
    with services.knowledge.read() as conn:
        assert conn.execute("SELECT count(*) FROM quest_quick_guides").fetchone()[0] == held


# ------------------------------------------------------------------- agreeing


@pytest.fixture
def previewed(quester: Client, guide: GuideWiki) -> tuple[dict[str, Any], dict[str, Any]]:
    """A run with two ticks, and a preview warning that one of them would go."""
    guide.says("Talk to Aris.", "Get the key.", "Leave.")
    run = tick(quester, launch(quester), 0, 1)
    guide.says("Talk to Aris.", "Find the key.", "Leave.")
    report = refresh(quester, run)
    assert (report["applied"], report["needs_confirmation"]) == (False, True)
    assert [s["title"] for s in report["removed"]] == ["Get the key."]
    assert quester.get(f"/runs/{run['id']}") == run
    return run, report


def test_agreeing_applies_exactly_what_was_previewed(
    quester: Client, previewed: tuple[dict[str, Any], dict[str, Any]]
) -> None:
    run, report = previewed
    done = refresh(quester, run, approval=report["approval"])
    assert done["applied"] is True
    assert [s["checked"] for s in done["run"]["steps"]] == [True, False, False]
    # And only once: the run it was about has moved on.
    refresh(quester, run, 409, approval=report["approval"])


def test_agreement_does_not_cover_a_newer_revision(
    quester: Client, guide: GuideWiki, previewed: tuple[dict[str, Any], dict[str, Any]]
) -> None:
    run, report = previewed
    guide.says("Speak with Aris at once.", "Find the key.", "Leave.")  # would cost both ticks
    error = refresh(quester, run, 409, approval=report["approval"])["error"]
    assert error["code"] == "stale_preview"
    assert quester.get(f"/runs/{run['id']}") == run

    again = refresh(quester, run)
    assert len(again["removed"]) == 2
    assert refresh(quester, run, approval=again["approval"])["applied"] is True


def test_agreement_does_not_cover_a_changed_run(
    quester: Client, previewed: tuple[dict[str, Any], dict[str, Any]]
) -> None:
    run, report = previewed
    changed = tick(quester, run, 2)
    assert refresh(quester, run, 409, approval=report["approval"])["error"]["code"] == (
        "stale_version"
    )
    # The new version alone doesn't make the old agreement fit.
    error = refresh(quester, changed, 409, approval=report["approval"])["error"]
    assert error["code"] == "stale_preview"


@pytest.mark.parametrize(
    "tampering", [{"preview_hash": "0" * 64}, {"parser_version": 999}, {"parser_version": None}]
)
def test_agreement_must_match_in_every_part(
    quester: Client,
    previewed: tuple[dict[str, Any], dict[str, Any]],
    tampering: dict[str, Any],
) -> None:
    run, report = previewed
    refresh(quester, run, 409, approval={**report["approval"], **tampering})
    assert quester.get(f"/runs/{run['id']}") == run


def test_agreement_is_for_one_run(
    quester: Client, previewed: tuple[dict[str, Any], dict[str, Any]]
) -> None:
    run, report = previewed
    twin = launch(quester.add_account("Twin A"))
    assert twin["id"] != run["id"]
    other = quester.as_account(quester.get("/accounts")[-1]["id"])
    refresh(other, twin, 409, approval=report["approval"])


# ------------------------------------------------------------------- repeated wording


def test_repeated_steps_are_ambiguous_not_paired_by_order(
    quester: Client, guide: GuideWiki
) -> None:
    guide.says("Climb down.", "Open the chest.", "Climb down.", "Leave.")
    run = tick(quester, launch(quester), 0, 1)
    # As many as before, but which is which can't be known.
    guide.says("Open the chest.", "Climb down.", "Leave.", "Climb down.")
    report = refresh(quester, run)
    assert report["applied"] is False
    assert Counter(s["title"] for s in report["ambiguous"]) == {"Climb down.": 2}
    assert [s["was_checked"] for s in report["ambiguous"]] == [True, False]

    done = refresh(quester, run, approval=report["approval"])["run"]
    assert {s["title"] for s in done["steps"] if s["checked"]} == {"Open the chest."}


def test_an_unchanged_list_keeps_repeated_steps(quester: Client, guide: GuideWiki) -> None:
    guide.says("Climb down.", "Open the chest.", "Climb down.")
    run = tick(quester, launch(quester), 0)
    guide.says("Climb down.", "Open the chest!", "Climb down.")
    report = refresh(quester, run)
    assert report["applied"] is True
    assert [s["checked"] for s in report["run"]["steps"]] == [True, False, False]


def test_v1_guide_survives_offline_and_reparses_on_next_launch(
    quester: Client, guide: GuideWiki, upstream: FakeUpstream
) -> None:
    guide.says("Old step.")
    launch(quester)
    with quester.http.app.state.services.knowledge.write() as conn:
        conn.execute("UPDATE quest_quick_guides SET parser_version=1")
    del upstream.handlers["runescape.wiki"]
    assert launch(quester.add_account("Offline"))["steps"][0]["title"] == "Old step."
    upstream.handlers["runescape.wiki"] = guide.answer
    guide.says("New step. [[File:Map.png]]")
    step = launch(quester.add_account("Online"))["steps"][0]
    assert step["detail"]["images"][0]["file"] == "Map.png"
