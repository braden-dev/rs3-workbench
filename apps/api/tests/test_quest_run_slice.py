"""Gate 1: a quest from launch to restart, through the public API."""

from collections.abc import Callable
from typing import Any

import pytest

from tests.fakes import Client

QUEST = "Chef's Assistant"


@pytest.fixture
def player(client: Client) -> Client:
    return client.add_account("Iron A", "ironman")


def launch(player: Client, **body: Any) -> dict[str, Any]:
    return player.post("/quests/launch", 201, quest=QUEST, **body)


def check(player: Client, run: dict[str, Any], index: int, checked: bool = True) -> dict[str, Any]:
    return player.put(
        f"/runs/{run['id']}/steps/{run['steps'][index]['id']}",
        checked=checked,
        expected_version=run["version"],
    )


def test_quest_from_launch_through_detour_and_back(player: Client) -> None:
    run = launch(player)
    assert run["title"] == QUEST
    assert run["steps_total"] == 18
    assert run["active_step_id"] == run["steps"][0]["id"]
    dialogue = run["steps"][1]["detail"]["dialogue"]
    assert dialogue[0] == {"option": 1, "text": "Do you have any quests for me?"}

    run = check(player, run, 0)
    run = check(player, run, 1)
    assert run["steps_checked"] == 2
    assert run["active_step_id"] == run["steps"][2]["id"]

    # Inspect an ingredient and how to get to the step, without leaving the run.
    steel = player.get("/items/acquisition", item="Steel bar")
    assert {route["method"] for route in steel["root"]["routes"]} >= {"craft"}
    travel = player.get("/travel/for-text", text=run["steps"][2]["title"])
    assert any(option["matched_on"] == "Falador" for option in travel)

    detour = player.post(
        f"/runs/{run['id']}/detours",
        201,
        title="Smelt a steel bar",
        steps=["Mine iron and coal", "Use a furnace"],
        expected_version=run["version"],
    )
    assert [crumb["title"] for crumb in detour["breadcrumbs"]] == [QUEST]
    assert detour["breadcrumbs"][0]["active_step_title"] == run["steps"][2]["title"]
    parent = player.get(f"/runs/{run['id']}")
    assert parent["status"] == "active"
    assert parent["open_detour_id"] == detour["id"]

    back = player.post(f"/runs/{detour['id']}/finish", expected_version=detour["version"])
    assert back["id"] == run["id"]
    assert back["status"] == "active"
    assert back["active_step_id"] == run["active_step_id"]
    assert back["open_detour_id"] is None


def test_stale_version_is_refused_and_changes_nothing(player: Client) -> None:
    run = launch(player)
    fresh = check(player, run, 0)
    step = run["steps"][1]["id"]

    error = player.put(
        f"/runs/{run['id']}/steps/{step}", 409, checked=True, expected_version=run["version"]
    )["error"]

    assert error["code"] == "stale_version"
    assert error["details"]["current_version"] == fresh["version"]
    assert player.get(f"/runs/{run['id']}") == fresh


def test_run_survives_restart_without_any_knowledge(
    player: Client, boot: Callable[..., Client], tmp_path: Any
) -> None:
    run = check(player, launch(player), 0)
    detour = player.post(
        f"/runs/{run['id']}/detours", 201, title="Bank", expected_version=run["version"]
    )

    restarted = boot().as_account(player.account_id)
    assert restarted.get(f"/runs/{detour['id']}") == detour

    # Now lose the wiki data altogether, with every upstream still offline.
    boot_again = _boot_with_empty_knowledge(boot, tmp_path)
    resumed = boot_again.as_account(player.account_id)
    assert resumed.get("/health")["has_knowledge"] is False
    back = resumed.post(f"/runs/{detour['id']}/finish", expected_version=detour["version"])
    assert back["steps"] == run["steps"]
    moved_on = check(resumed, back, 1)
    assert moved_on["steps_checked"] == 2

    prep = resumed.get(f"/quests/runs/{run['id']}/prep")
    assert "Steel bar" in [item["name"] for item in prep["items"]]
    # Look-ups say "nothing known" instead of failing.
    assert resumed.get("/items/acquisition", item="Steel bar")["root"]["state"] == (
        "no_known_source"
    )
    assert resumed.get("/items/search", q="steel") == []
    assert resumed.get("/pulse")
    assert resumed.get("/wishlist") == []
    resumed.post("/quests/launch", 502, quest="Demon Slayer")


def _boot_with_empty_knowledge(boot: Callable[..., Client], tmp_path: Any) -> Client:
    boot().http.__exit__(None, None, None)
    for file in (tmp_path / "data").glob("knowledge.db*"):
        file.unlink()
    return boot()


def test_legacy_pause_and_resume_leave_every_guide_editable(player: Client) -> None:
    quest = launch(player)
    other = player.post("/runs", 201, title="Shopping", steps=["Buy buckets"])
    for action in ("pause", "resume"):
        assert (
            player.post(f"/runs/{quest['id']}/{action}", expected_version=quest["version"]) == quest
        )
        assert player.get(f"/runs/{other['id']}") == other


@pytest.mark.parametrize("outcome", ["completed", "archived"])
def test_parent_can_close_first(player: Client, outcome: str) -> None:
    run = launch(player)
    detour = player.post(
        f"/runs/{run['id']}/detours", 201, title="Bank", expected_version=run["version"]
    )
    player.post(f"/runs/{run['id']}/finish", expected_version=run["version"], outcome=outcome)
    assert player.get(f"/runs/{detour['id']}")["status"] == "active"
    parent = player.post(f"/runs/{detour['id']}/finish", expected_version=detour["version"])
    assert parent["status"] == outcome
    assert player.get("/runs") == []


def test_nested_detours_pop_one_level_at_a_time(player: Client) -> None:
    run = launch(player)
    stack = [run]
    for title in ("First", "Second"):
        top = stack[-1]
        stack.append(
            player.post(
                f"/runs/{top['id']}/detours", 201, title=title, expected_version=top["version"]
            )
        )
    assert [crumb["title"] for crumb in stack[-1]["breadcrumbs"]] == [QUEST, "First"]
    second = stack.pop()
    first = player.post(f"/runs/{second['id']}/finish", expected_version=second["version"])
    assert (first["title"], first["status"]) == ("First", "active")


def test_quest_can_be_launched_as_a_detour(player: Client) -> None:
    errand = player.post("/runs", 201, title="Errands", steps=["Do a quest"])
    quest = launch(player, parent_run_id=errand["id"], expected_version=errand["version"])
    assert quest["parent_run_id"] == errand["id"]
    assert quest["steps_total"] == 18


def test_pin_comes_due_on_its_step(player: Client) -> None:
    run = launch(player)
    run = player.post(
        f"/runs/{run['id']}/pins",
        201,
        text="Bring a cake tin",
        trigger_step_id=run["steps"][1]["id"],
        expected_version=run["version"],
    )
    assert run["pins"][0]["due"] is False
    run = check(player, run, 0)
    assert run["pins"][0]["due"] is True
    pin = run["pins"][0]["id"]
    run = player.put(
        f"/runs/{run['id']}/pins/{pin}", resolved=True, expected_version=run["version"]
    )
    assert run["pins"][0] == {**run["pins"][0], "resolved": True, "due": False}


def test_unticking_returns_to_that_step(player: Client) -> None:
    run = check(player, check(player, launch(player), 0), 1)
    run = check(player, run, 0, checked=False)
    assert run["active_step_id"] == run["steps"][0]["id"]
    assert run["steps"][0]["checked_at"] is None


def test_prep_is_account_aware(client: Client) -> None:
    def cooking(player: Client) -> list[tuple[str, str]]:
        prep = player.get("/quests/prep", quest=QUEST)
        return [(r["label"], r["status"]) for r in prep["requirements"] if "Cooking" in r["label"]]

    main = cooking(client.add_account("Main A", "main"))
    iron = cooking(client.add_account("Iron A", "ironman"))
    assert main == [("32 Cooking", "unknown")]
    assert iron[0][0] == "32 Cooking"
    assert "or partial completion of Visions of Havenhythe" in iron[1][0]

    free = client.add_account("Free A", "main", is_members=False)
    assert free.get("/quests/prep", quest="Plague's End")["status"] == "unmet"
    hardcore = client.add_account("Hard A", "hardcore_ironman")
    assert hardcore.get("/quests/prep", quest="Plague's End")["warn_combat"] is True


def test_launch_reuses_the_snapshot_and_applies_the_first_action(player: Client) -> None:
    guide = player.get("/quests/guide", quest=QUEST)
    player.get("/quests/prep", quest=QUEST)
    assert player.get("/runs") == []
    first = guide["steps"][0]
    step = {"index": 0, "section": first["section"], "title": first["title"]}
    player.post(
        "/quests/launch",
        409,
        quest=QUEST,
        initial_action={"kind": "check", "step": {**step, "title": "different step"}},
    )
    assert player.get("/runs") == []
    run = launch(player, initial_action={"kind": "check", "step": step})
    assert run["steps_checked"] == 1
    assert not run["legacy_unstarted"]
    assert player.post("/quests/launch", 200, quest=QUEST) == run
    pinned = player.post(
        "/quests/launch",
        200,
        quest=QUEST,
        initial_action={"kind": "pin", "step": step, "text": "Cake"},
    )
    assert pinned["pins"][0]["trigger_step_id"] == run["steps"][0]["id"]
    assert pinned["id"] == run["id"]
    assert len(player.get("/runs")) == 1
    assert launch(player, allow_duplicate=True)["id"] != run["id"]


def test_earlier_steps_and_versioned_archive_round_trip(player: Client) -> None:
    run = launch(player)
    dest = run["steps"][6]["id"]
    path = f"/runs/{run['id']}"
    run = player.post(f"{path}/pins", 201, text="Keep this", expected_version=run["version"])
    earlier = player.post(f"{path}/check-earlier", step_id=dest, expected_version=run["version"])
    assert earlier["version"] == run["version"] + 1
    assert earlier["active_step_id"] == dest
    assert [step["checked"] for step in earlier["steps"]] == [True] * 6 + [False] * 12
    player.post(f"{path}/check-earlier", 409, step_id=dest, expected_version=run["version"])
    archived = player.post(
        f"{path}/finish", outcome="archived", expected_version=earlier["version"]
    )
    assert player.get("/runs") == []
    player.post(f"{path}/restore", 409, expected_version=earlier["version"])
    player.add_account("Another").post(f"{path}/restore", 404, expected_version=archived["version"])
    restored = player.post(f"{path}/restore", expected_version=archived["version"])
    for field in ("steps", "pins", "active_step_id", "status"):
        assert restored[field] == earlier[field]
    assert restored["version"] == archived["version"] + 1
    player.post(f"{path}/restore", 409, expected_version=restored["version"])


def test_concurrent_launches_share_one_checklist(player: Client) -> None:
    from concurrent.futures import ThreadPoolExecutor

    player.get("/quests/guide", quest=QUEST)

    def track(_: int) -> tuple[int, str]:
        result = player.http.post(
            "/api/quests/launch", params={"account_id": player.account_id}, json={"quest": QUEST}
        )
        return result.status_code, result.json()["id"]

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(track, range(4)))
    assert sorted(status for status, _ in results) == [200, 200, 200, 201]
    assert len({run_id for _, run_id in results}) == 1


def test_a_second_preview_tick_does_not_rewind_a_checklist(player: Client) -> None:
    run = launch(player)
    first = run["steps"][0]
    step = {"index": 0, "section": first["section"], "title": first["title"]}
    advanced = check(player, check(player, run, 0), 1)
    assert (
        player.post(
            "/quests/launch", 200, quest=QUEST, initial_action={"kind": "check", "step": step}
        )
        == advanced
    )


def test_first_cursor_move_can_link_a_guide_and_undo_an_archive(player: Client) -> None:
    parent = player.post("/runs", 201, title="Plan")
    step = player.get("/quests/guide", quest=QUEST)["steps"][4]
    run = launch(
        player,
        parent_run_id=parent["id"],
        expected_version=parent["version"],
        initial_action={
            "kind": "activate",
            "step": {"index": 4, "section": step["section"], "title": step["title"]},
        },
    )
    assert run["current_step_index"] == 4
    path = f"/runs/{run['id']}"
    archived = player.post(
        f"{path}/finish", outcome="archived", expected_version=run["version"], return_closed=True
    )
    assert archived["id"] == run["id"]
    restored = player.post(f"{path}/restore", expected_version=archived["version"])
    assert restored["current_step_index"] == 4
    assert restored["parent_title"] == parent["title"]
    assert player.get(f"/runs/{parent['id']}")["version"] == parent["version"]


def test_surrogate_step_ids_return_422_not_500(player: Client) -> None:
    run = launch(player)
    path = f"/runs/{run['id']}"
    headers = {"Content-Type": "application/json"}
    body = f'{{"expected_version": {run["version"]}, "step_id": "\\ud800"}}'
    player.request("POST", f"{path}/check-earlier", 422, headers=headers, content=body)
    player.request("PUT", f"{path}/active-step", 422, headers=headers, content=body)
