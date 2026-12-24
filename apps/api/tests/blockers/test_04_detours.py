"""P1: a parent's place is kept while a detour is open, and runs belong to one player."""

import re
from typing import Any

import pytest

from rs3_workbench.config import REPO_ROOT
from rs3_workbench.core.accounts import AccountContext
from rs3_workbench.core.runs import RunDraft
from rs3_workbench.errors import InvalidStateError
from tests.fakes import Client, FakeUpstream, ScriptedModel, add_shared, propose

WEB = REPO_ROOT / "apps" / "web" / "src"


@pytest.fixture
def paused(player: Client) -> dict[str, Any]:
    """A quest run that is waiting for a detour."""
    run = player.post("/quests/launch", 201, quest="Chef's Assistant")
    body = {"title": "Get a bucket", "steps": ["Buy it"], "expected_version": run["version"]}
    detour = player.post(f"/runs/{run['id']}/detours", 201, **body)
    run = player.get(f"/runs/{run['id']}")
    assert run["open_detour_id"] == detour["id"]
    return run


def test_a_waiting_parent_refuses_progress(
    player: Client, paused: dict[str, Any], upstream: FakeUpstream
) -> None:
    asked = len(upstream.requests)
    path, step = f"/runs/{paused['id']}", paused["steps"][5]["id"]
    version = {"expected_version": paused["version"]}  # not merely stale
    refusals = [
        player.put(f"{path}/active-step", 409, step_id=step, **version),
        player.put(f"{path}/steps/{step}", 409, checked=True, **version),
        player.post(f"/quests{path}/refresh-guide", 409, **version),
    ]
    assert {r["error"]["code"] for r in refusals} == {"invalid_state"}
    assert player.get(path) == paused
    assert len(upstream.requests) == asked


def test_a_detour_opened_during_a_refresh_wins(player: Client, upstream: FakeUpstream) -> None:
    run = player.post("/quests/launch", 201, quest="Chef's Assistant")
    services = player.http.app.state.services
    ctx: AccountContext = services.accounts.context(player.account_id)
    services.runs.push_detour(ctx, run["id"], RunDraft(module_id="core", title="D"), run["version"])
    parent = player.get(f"/runs/{run['id']}")
    with pytest.raises(InvalidStateError):
        services.runs.reconcile(
            ctx, run["id"], RunDraft(module_id="quests", title="Q"), parent["version"]
        )
    assert player.get(f"/runs/{run['id']}")["steps"] == run["steps"]


def test_closing_the_detour_returns_to_the_same_step(
    player: Client, paused: dict[str, Any]
) -> None:
    player.put(
        f"/runs/{paused['id']}/active-step",
        409,
        step_id=paused["steps"][9]["id"],
        expected_version=paused["version"],
    )
    detour = player.get(f"/runs/{paused['open_detour_id']}")
    parent = player.post(f"/runs/{detour['id']}/finish", expected_version=detour["version"])
    assert parent["id"] == paused["id"]
    assert parent["active_step_id"] == paused["active_step_id"]
    assert [s["checked"] for s in parent["steps"]] == [s["checked"] for s in paused["steps"]]


def test_a_suggested_tick_is_refused_too(player: Client, model: ScriptedModel) -> None:
    run = player.post("/runs", 201, title="Plan", steps=["One", "Two"])
    proposal = propose(player, model, "set_step_checked", {"step_id": run["steps"][0]["id"]})
    player.post(f"/runs/{run['id']}/detours", 201, title="D", expected_version=run["version"])
    parent = player.get(f"/runs/{run['id']}")
    fresh = {**proposal, "id": "again", "expected_version": parent["version"]}
    for attempt in (proposal, fresh):
        player.post("/proposals/apply", 409, **attempt)
    assert player.get(f"/runs/{run['id']}") == parent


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
    """The run tab, Ask bar and item detours can't disagree if only one of them chooses."""
    choosing = re.compile(r'\.status === "active"\)')
    choosers = {
        path.name
        for path in WEB.rglob("*.ts*")
        if choosing.search(path.read_text()) and "useRuns()" in path.read_text()
    }
    assert choosers == {"displayedRun.ts"}
    for user in ("run/RunTab.tsx", "aside/AskBar.tsx", "items/Acquisition.tsx"):
        assert "useDisplayedRun()" in (WEB / "features" / user).read_text(), user
