"""Reading quick guides, and lining a run up with a newer revision of one."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from rs3_workbench.adapters.wiki_pages import PageSource, parse_quick_guide
from rs3_workbench.core.accounts import AccountStore
from rs3_workbench.core.policy import AccountMode
from rs3_workbench.core.runs import RunDraft, RunEngine
from rs3_workbench.core.steps import StepDraft
from rs3_workbench.db.connection import open_workspace
from rs3_workbench.sync.seed import golden_guides
from tests.fakes import Client, FakeUpstream


def test_golden_guides_parse_completely() -> None:
    chef, plague = golden_guides()
    assert (len(chef.steps), len(plague.steps)) == (18, 108)
    assert chef.requirements.is_members is False
    assert {need.skill for need in plague.requirements.skills} >= {"Agility", "Woodcutting"}
    assert all(need.level == 75 for need in plague.requirements.skills)
    charm = next(need for need in plague.requirements.items if need.name == "Spirit shard")
    assert charm.quantity == 200


def test_dialogue_choices_keep_their_number_keys() -> None:
    source = PageSource(
        "Test/Quick guide",
        1,
        1,
        "==One==\n{{Checklist|\n* Talk to [[Bob]]. {{Chat options|2|1 Yes please|~}}\n}}",
    )
    (step,) = parse_quick_guide(None, source).steps
    assert step.title == "Talk to Bob."
    assert step.detail["links"] == [{"page": "Bob", "label": "Bob"}]
    assert step.detail["dialogue"]


@pytest.fixture
def engine(tmp_path: Path) -> Any:
    db = open_workspace(tmp_path / "workspace.db")
    store = AccountStore(db)
    account = store.create(rsn="Iron A", account_mode=AccountMode.IRONMAN, is_members=True)
    yield RunEngine(db), store.context(account.id)
    db.close()


def draft(*titles: str) -> RunDraft:
    steps = [StepDraft(section="S", title=title) for title in titles]
    return RunDraft(module_id="quests", title="Q", steps=steps, source_revid=len(titles))


def tick(engine: RunEngine, ctx: Any, run: Any, *positions: int) -> Any:
    for position in positions:
        run = engine.set_step_checked(ctx, run.id, run.steps[position].id, True, run.version)
    return run


def test_reconcile_keeps_ticks_through_rewording_elsewhere(engine: Any) -> None:
    runs, ctx = engine
    run = tick(runs, ctx, runs.start(ctx, draft("Talk to Bob", "Get an axe", "Leave")), 0, 1)
    report = runs.reconcile(
        ctx, run.id, draft("Prepare", "Get an AXE!", "Talk to Bob.", "Go home"), run.version
    )
    assert report.applied is True
    assert [(s.title, s.checked) for s in report.run.steps] == [
        ("Prepare", False),
        ("Get an AXE!", True),
        ("Talk to Bob.", True),
        ("Go home", False),
    ]
    assert {s.id for s in report.run.steps} >= {run.steps[0].id, run.steps[1].id}


def test_reconcile_asks_before_losing_a_tick(engine: Any) -> None:
    runs, ctx = engine
    run = tick(runs, ctx, runs.start(ctx, draft("Talk to Bob", "Leave")), 0)
    changed = draft("Talk to Alice", "Leave")

    report = runs.reconcile(ctx, run.id, changed, run.version)
    assert (report.applied, report.needs_confirmation) == (False, True)
    assert [(s.title, s.was_checked) for s in report.removed] == [("Talk to Bob", True)]
    assert runs.get(ctx, run.id) == run

    confirmed = runs.reconcile(ctx, run.id, changed, run.version, report.approval)
    assert confirmed.applied is True
    assert [s.checked for s in confirmed.run.steps] == [False, False]


def test_refresh_guide_over_http(client: Client, upstream: FakeUpstream) -> None:
    player = client.add_account("Iron A", "ironman")
    run = player.post("/quests/launch", 201, quest="Chef's Assistant")
    path = f"/quests/runs/{run['id']}/refresh-guide"
    # The wiki being down leaves the run exactly as it was.
    player.post(path, 502, expected_version=run["version"])
    assert player.get(f"/runs/{run['id']}") == run

    first = run["steps"][0]
    text = f"=={first['section']}==\n{{{{Checklist|\n* {first['title']}\n* New ending.\n}}}}"

    def wiki(request: httpx.Request) -> httpx.Response:
        titles = request.url.params["titles"].split("|")
        revision = {"revid": 999, "slots": {"main": {"content": text}}}
        pages = [{"title": t, "pageid": 1, "revisions": [revision]} for t in titles]
        return httpx.Response(200, json={"query": {"pages": pages}})

    upstream.handlers["runescape.wiki"] = wiki
    report = player.post(path, expected_version=run["version"])
    assert report["applied"] is True
    assert report["matched"] == 1
    assert [s["title"] for s in report["run"]["steps"]] == [first["title"], "New ending."]


def test_first_launch_of_an_unsaved_quest_fetches_it(
    boot: Callable[..., Client], upstream: FakeUpstream
) -> None:
    def wiki(request: httpx.Request) -> httpx.Response:
        text = "==A==\n{{Checklist|\n* Only step.\n}}"
        revision = {"revid": 5, "slots": {"main": {"content": text}}}
        pages = [
            {"title": t, "pageid": 1, "revisions": [revision]}
            for t in request.url.params["titles"].split("|")
        ]
        return httpx.Response(200, json={"query": {"pages": pages}})

    upstream.handlers["runescape.wiki"] = wiki
    player = boot().add_account("Main A")
    assert player.post("/quests/launch", 201, quest="Demon Slayer")["steps_total"] == 1
    asked = len(upstream.requests)
    player.post("/quests/launch", 200, quest="Demon Slayer")
    assert len(upstream.requests) == asked  # from the cache this time


def test_reference_images_stay_with_their_step() -> None:
    text = """==Puzzle==
{{Checklist|
* Talk to [[Bob]]. [[File:Bob's map.png|thumb|300px|Go to [[Varrock|the city]].]]
*: [[Image:Gate.jpg|right|Entrance]]
* See picture for reference.
<gallery widths="200">
File:Solution 1.png|Before
Image:Solution 2.png|After
Exit.webp
</gallery>
* Walk out.
}}
[[File:Route.png]]
Some other text
[[File:Unrelated.png]]
"""
    guide = parse_quick_guide(None, PageSource("Test/Quick guide", 1, 1, text))
    assert guide.parser_version == 2
    first, second, last = guide.steps
    assert first.title == "Talk to Bob."
    assert first.detail["links"] == [{"page": "Bob", "label": "Bob"}]
    url = "https://runescape.wiki/w/Special:FilePath/Bob%27s%20map.png"
    assert first.detail["images"][0] == {
        "file": "Bob's map.png",
        "caption": "Go to the city.",
        "url": url,
        "thumb_url": url + "?width=640",
    }
    assert first.detail["images"][1]["caption"] == "Entrance"
    assert [i["file"] for i in second.detail["images"]] == [
        "Solution 1.png",
        "Solution 2.png",
        "Exit.webp",
    ]
    assert [i["file"] for i in last.detail["images"]] == ["Route.png"]


def test_badges_and_unsafe_file_names_are_not_references() -> None:
    text = """==One==
{{Checklist|
* Go. [[File:Badge.png|link=]] [[File:Coins.png|32px]] [[Image:Bob chathead.png]]
[[File:Mining_icon.png]] [[File:Key.png|link=Key]] [[File:X.png|x20px]]
[[File:../escape.png]] [[File:https://elsewhere/evil.png]] [[File:bad.png?url=evil.png]]
}}"""
    (step,) = parse_quick_guide(None, PageSource("Test/Quick guide", 1, 1, text)).steps
    assert (step.title, step.detail) == ("Go.", {})
