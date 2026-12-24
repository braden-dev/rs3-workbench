"""Gate 5b: the Ask bar's bounded loop, and proposals that apply exactly once."""

import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx

from tests.fakes import Client, ScriptedModel, propose, undo


def start_quest(player: Client) -> dict[str, Any]:
    return player.post("/quests/launch", 201, quest="Chef's Assistant")


def test_ai_off_still_answers_from_the_database(client: Client) -> None:
    player = client.add_account("Iron A", "ironman")
    assert client.get("/llm/status")["is_offline"] is True
    run = start_quest(player)
    answer = player.post("/ask", question="Where do I get a rune bar for Plague's End?")
    assert answer["mode"] == "deterministic"
    assert answer["error"] is None
    titles = [card["title"] for card in answer["evidence"]]
    assert "Getting Rune bar" in titles
    assert "Quest: Plague's End" in titles
    assert f"Run: {run['title']}" in titles
    assert [card["id"] for card in answer["evidence"]] == [
        f"E{n}" for n in range(1, len(titles) + 1)
    ]


def test_answers_cite_real_evidence_only(player: Client, model: ScriptedModel) -> None:
    model.says("Smith it yourself [E1]. Costs 998 GP [E99]. A shop may have it [E99].")
    answer = player.post("/ask", question="How do I get a rune bar?")
    assert answer["mode"] == "ai"
    # The price goes with the citation that was meant to back it, not just the citation.
    assert "998" not in json.dumps(answer)
    assert "Costs" not in answer["text"]
    assert answer["cited"] == ["E1"]
    assert "E99" not in answer["text"]
    sent = model.requests[0]
    assert sent["model"] == "qwen"
    assert "Getting Rune bar" in sent["messages"][1]["content"]


def test_tool_loop_stops_after_two_rounds(player: Client, model: ScriptedModel) -> None:
    model.calls(("search_names", {"query": "steel"}))  # repeated for ever
    answer = player.post("/ask", question="What now?")
    assert len(model.requests) == 3
    assert [request["tool_choice"] for request in model.requests] == ["auto", "auto", "none"]
    assert answer["tool_rounds"] == 2
    assert answer["mode"] == "deterministic"
    assert answer["error"]


def test_tool_arguments_are_validated_and_scoped(player: Client, model: ScriptedModel) -> None:
    other = player.add_account("Other A", "ironman")
    other.post("/runs", 201, title="Someone else's plan")
    model.calls(
        ("get_current_run", {"account_id": other.account_id}),
        ("get_item_sources", {"item": "Rune bar", "quantity": 0}),
        ("drop_tables", {}),
        ("find_travel", {"destination": "Falador"}),
    )
    model.says("ok")
    player.post("/ask", question="What now?")
    smuggled, invalid, unknown, fine = model.tool_results()
    assert smuggled.startswith("ERROR: Invalid arguments: account_id")
    assert "quantity" in invalid
    assert "no tool called" in unknown
    assert "Falador" in fine
    assert "Someone else's plan" not in json.dumps(model.requests)


def test_provider_failure_falls_back_to_facts(player: Client, model: ScriptedModel) -> None:
    model.turns.append({"nonsense": True})
    answer = player.post("/ask", question="How do I get a rune bar?")
    assert answer["mode"] == "deterministic"
    assert answer["error"]
    assert answer["evidence"]


def test_slow_provider_hits_the_deadline(boot: Callable[..., Client]) -> None:
    class Hanging(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("too slow", request=request)

    client = boot(llm=Hanging(), llm_deadline_s=0.2)
    client.post("/llm/profiles/env/default")
    answer = client.add_account("Main A").post("/ask", question="Hello?")
    assert "in time" in answer["error"]


# -------------------------------------------------------------------------- proposals


def test_proposing_changes_nothing(player: Client, model: ScriptedModel) -> None:
    proposal = propose(player, model, "add_wishlist_item", {"item_name": "rune bar"})
    assert proposal["account_id"] == player.account_id
    assert proposal["summary"] == "Add 1 × Rune bar to the wishlist"
    assert player.get("/wishlist") == []


def test_apply_is_idempotent_even_when_racing(player: Client, model: ScriptedModel) -> None:
    proposal = propose(player, model, "add_wishlist_item", {"item_name": "Rune bar"})
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: player.post("/proposals/apply", **proposal), range(4)))
    assert sorted(r["replayed"] for r in results) == [False, True, True, True]
    assert len({r["wishlist_item_id"] for r in results}) == 1
    assert len(player.get("/wishlist")) == 1

    tampered = {**proposal, "payload": {**proposal["payload"], "quantity": 99}}
    player.post("/proposals/apply", 409, **tampered)

    for expected_replay in (False, True):
        undone = undo(player, results[0])
        assert undone["replayed"] is expected_replay
    assert player.get("/wishlist") == []


def test_run_proposals_are_bound_to_the_version_seen(player: Client, model: ScriptedModel) -> None:
    run = start_quest(player)
    step = run["steps"][0]["id"]
    proposal = propose(player, model, "set_step_checked", {"step_id": step})
    assert proposal["expected_version"] == run["version"]
    # The player moves on before clicking.
    player.put(
        f"/runs/{run['id']}/active-step",
        step_id=run["steps"][3]["id"],
        expected_version=run["version"],
    )
    error = player.post("/proposals/apply", 409, **proposal)["error"]
    assert error["code"] == "stale_version"
    assert player.get(f"/runs/{run['id']}")["steps_checked"] == 0


def test_detour_proposal_applies_and_undoes(player: Client, model: ScriptedModel) -> None:
    run = start_quest(player)
    proposal = propose(
        player, model, "push_detour", {"title": "Get a steel bar", "steps": ["Smelt it"]}
    )
    applied = player.post("/proposals/apply", **proposal)
    detour = player.get(f"/runs/{applied['run_id']}")
    assert (detour["parent_run_id"], detour["steps_total"]) == (run["id"], 1)
    undone = undo(player, applied)
    assert undone["run_id"] == run["id"]
    assert player.get(f"/runs/{run['id']}")["status"] == "active"


def test_pin_and_step_proposals_undo(player: Client, model: ScriptedModel) -> None:
    run = start_quest(player)
    for kind, payload in (
        ("add_pin", {"text": "Bring logs", "step_id": run["steps"][3]["id"]}),
        ("set_step_checked", {"step_id": run["steps"][0]["id"]}),
    ):
        proposal = propose(player, model, kind, payload)
        applied = player.post("/proposals/apply", **proposal)
        changed = player.get(f"/runs/{run['id']}")
        assert changed["pins"] or changed["steps_checked"]
        assert applied["post_apply_version"] == changed["version"]
        undo(player, applied)
        after = player.get(f"/runs/{run['id']}")
        assert (after["pins"], after["steps_checked"]) == ([], 0)


def test_proposals_belong_to_one_character(player: Client, model: ScriptedModel) -> None:
    proposal = propose(player, model, "add_wishlist_item", {"item_name": "Rune bar"})
    other = player.add_account("Other A")
    other.post("/proposals/apply", 422, **proposal)
    undo(other, player.post("/proposals/apply", **proposal), 404)
    # Forging the account on the proposal doesn't reach the other character's run either.
    run = start_quest(player)
    forged = {
        "id": "forged",
        "proposal_type": "set_step_checked",
        "payload": {"run_id": run["id"], "step_id": run["steps"][0]["id"]},
        "summary": "",
        "account_id": other.account_id,
        "expected_version": run["version"],
    }
    other.post("/proposals/apply", 404, **forged)


def test_profiles_can_be_saved_and_never_hold_keys(boot: Callable[..., Client]) -> None:
    client = boot(llm_allowed_urls="http://gpu:8888/v1")
    draft = {
        "name": "GPU box",
        "adapter_type": "openai_compat",
        "base_url": "http://gpu:8888/v1/",
        "model": "qwen",
        "enable_thinking": True,
    }
    saved = client.post("/llm/profiles", 201, **draft)
    assert saved["base_url"] == "http://gpu:8888/v1"
    client.post(f"/llm/profiles/{saved['id']}/default")
    defaults = [p["id"] for p in client.get("/llm/profiles") if p["is_default"]]
    assert defaults == [saved["id"]]
    client.post("/llm/profiles/off/default")
    assert client.get("/llm/status")["profile"]["id"] == "off"
    client.post("/llm/profiles", 422, **{**draft, "base_url": "http://user:pass@gpu/v1"})
    client.post("/llm/profiles", 422, **{**draft, "base_url": "file:///etc/passwd"})
    client.request("PUT", "/llm/profiles/off", 422, json=draft)
    client.request("DELETE", f"/llm/profiles/{saved['id']}", 204)
    client.request("DELETE", f"/llm/profiles/{saved['id']}", 404)
