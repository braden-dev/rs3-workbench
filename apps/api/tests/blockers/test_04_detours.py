"""P1: a parent's place is kept while a detour is open, and runs belong to one player."""

from typing import Any

import pytest

from rs3_workbench.config import REPO_ROOT
from tests.fakes import Client, ScriptedModel, add_shared, propose

WEB = REPO_ROOT / "apps" / "web" / "src"


@pytest.fixture
def linked(player: Client) -> dict[str, Any]:
    """A quest run that is linked to a detour."""
    run = player.post("/quests/launch", 201, quest="Chef's Assistant")
    body = {"title": "Get a bucket", "steps": ["Buy it"], "expected_version": run["version"]}
    detour = player.post(f"/runs/{run['id']}/detours", 201, **body)
    run = player.get(f"/runs/{run['id']}")
    assert run["open_detour_id"] == detour["id"]
    return run


def test_parent_and_siblings_keep_independent_places(
    player: Client, linked: dict[str, Any]
) -> None:
    path = f"/runs/{linked['id']}"
    sibling = player.post(
        f"{path}/detours", 201, title="Second", expected_version=linked["version"]
    )
    step = linked["steps"][5]["id"]
    moved = player.put(f"{path}/active-step", step_id=step, expected_version=linked["version"])
    marked = player.put(f"{path}/steps/{step}", checked=True, expected_version=moved["version"])
    pinned = player.post(f"{path}/pins", 201, text="Bank", expected_version=marked["version"])
    assert pinned["unresolved_pins_count"] == 1
    assert pinned["current_step_index"] == 6
    detour = player.get(f"/runs/{linked['open_detour_id']}")
    assert detour["breadcrumbs"][-1]["active_step_title"] == pinned["current_step_title"]
    parent = player.post(f"/runs/{detour['id']}/finish", expected_version=detour["version"])
    assert parent["active_step_id"] == pinned["active_step_id"]
    assert parent["steps"] == pinned["steps"]
    assert parent["open_detour_id"] == sibling["id"]
    assert sibling["parent_title"] == linked["title"]


def test_a_suggested_tick_still_works_on_a_parent(player: Client, model: ScriptedModel) -> None:
    run = player.post("/runs", 201, title="Plan", steps=["One", "Two"])
    proposal = propose(player, model, "set_step_checked", {"step_id": run["steps"][0]["id"]})
    player.post(f"/runs/{run['id']}/detours", 201, title="D", expected_version=run["version"])
    player.post("/proposals/apply", **proposal)
    assert player.get(f"/runs/{run['id']}")["steps_checked"] == 1


def test_runs_cannot_be_shared(team: tuple[Client, Client]) -> None:
    a, b = team
    a.post("/runs", 422, title="Ours", owner_type="group")
    a.post("/quests/launch", 422, quest="Chef's Assistant", owner_type="group")
    run = a.post("/runs", 201, title="Mine", steps=["One"])
    b.get(f"/runs/{run['id']}", 404)
    b.post(f"/runs/{run['id']}/detours", 404, title="D", expected_version=run["version"])


def test_a_shared_run_from_an_earlier_version_is_left_alone(team: tuple[Client, Client]) -> None:
    a, b = team
    run = a.post("/runs", 201, title="Ours", steps=["One"])
    group = next(iter(a.get("/groups")))["id"]
    with a.http.app.state.services.workspace.write() as conn:
        conn.execute("UPDATE runs SET owner_type = 'group', owner_id = ?", (group,))
    own = b.post("/runs", 201, title="Own")
    for player in team:
        player.get(f"/runs/{run['id']}", 404)
        player.post(f"/runs/{run['id']}/pause", 404, expected_version=run["version"])
        assert run["id"] not in [r["id"] for r in player.get("/runs")]
    assert b.get(f"/runs/{own['id']}")["status"] == "active"
    with a.http.app.state.services.workspace.read() as conn:
        assert conn.execute("SELECT count(*) FROM runs WHERE owner_type = 'group'").fetchone()[0]


def test_the_group_wishlist_and_teammate_checks_still_work(team: tuple[Client, Client]) -> None:
    a, b = team
    item = add_shared(a, "Rune bar")
    assert b.post(f"/wishlist/{item['id']}/claim")["claimed_by_rsn"] == "Player B"
    result = a.get("/items/acquisition", item="Rune bar")
    assert any(route["teammates"] for route in result["root"]["routes"])


def test_ask_is_about_the_run_it_is_given(player: Client, model: ScriptedModel) -> None:
    older = player.post("/runs", 201, title="Older", steps=["One"])
    player.post("/runs", 201, title="Newer", steps=["Uno"])
    model.calls(("propose_action", {"proposal_type": "add_pin", "payload": {"text": "Remember"}}))
    model.says("Shall I?")
    answer = player.post("/ask", question="Pin that", run_id=older["id"])
    assert answer["proposals"][0]["payload"]["run_id"] == older["id"]


def test_one_selector_decides_which_run_is_on_screen() -> None:
    """The run tab, chat and item detours can't disagree if only one of them chooses."""
    assert 'status === "active"' not in (WEB / "features/run/displayedRun.ts").read_text()
    for user in (
        "run/RunTab.tsx",
        "chat/Chat.tsx",
        "items/Acquisition.tsx",
        "aside/QuickLookup.tsx",
    ):
        assert "useDisplayedRun()" in (WEB / "features" / user).read_text(), user
