"""Gate 2: eligibility and ranking for every kind of account."""

import json
from pathlib import Path
from typing import Any

import pytest

from rs3_workbench.sync.seed import import_snapshot
from tests.fakes import Client, FakeUpstream, player_payload, serve_players, serve_prices

ALL_MODES = ("main", "ironman", "hardcore_ironman", "group_ironman", "competitive_gim")
RUNE_BAR = 2363
LUMINITE = 44820
RUNITE_ORE = 451


def sources(player: Client, item: str, **params: Any) -> dict[str, Any]:
    return player.get("/items/acquisition", item=item, **params)


def methods(result: dict[str, Any], kind: str = "routes") -> list[str]:
    """Methods in ranked order, each listed once."""
    return list(dict.fromkeys(route["method"] for route in result["root"][kind]))


def route_of(result: dict[str, Any], method: str) -> dict[str, Any]:
    root = result["root"]
    return next(r for r in [*root["routes"], *root["blocked_routes"]] if r["method"] == method)


def item_ids(client: Client) -> dict[str, int]:
    services = client.http.app.state.services
    with services.knowledge.read() as conn:
        rows = conn.execute("SELECT item_name, item_ids_json FROM items")
        return {row["item_name"]: json.loads(row["item_ids_json"])[0] for row in rows}


@pytest.mark.parametrize("mode", ALL_MODES)
def test_only_mains_are_offered_the_grand_exchange(client: Client, mode: str) -> None:
    result = sources(client.add_account("Someone", mode), "Rune bar")
    if mode == "main":
        assert "ge" in methods(result)
        assert result["suppressed"] == []
    else:
        assert "ge" not in methods(result) + methods(result, "blocked_routes")
        assert "Grand Exchange" in result["suppressed"][0]
        assert result["craft_vs_buy"] is None


def test_ranking_differs_by_policy(client: Client, upstream: FakeUpstream) -> None:
    ids = item_ids(client)
    serve_prices(upstream, {ids["Rune bar"]: {"high": 9000, "low": 8000}})
    main = methods(sources(client.add_account("Main A"), "Rune bar"))
    iron = methods(sources(client.add_account("Iron A", "ironman"), "Rune bar"))
    assert main[0] == "ge"
    assert iron[0] == "craft"
    assert iron[-1] == "drop"


def test_bonds_are_the_ironman_exception(client: Client) -> None:
    result = sources(client.add_account("Iron A", "ironman"), "Bond")
    assert methods(result)[0] == "ge"
    assert result["suppressed"] == []


def test_membership_blocks_at_every_depth(client: Client) -> None:
    free = sources(client.add_account("Free A", "ironman", is_members=False), "Super restore (4)")
    assert free["root"]["routes"] == []
    assert free["root"]["status"] == "unmet"
    assert all("Members only" in r["blocked_by"] for r in free["root"]["blocked_routes"])
    member = sources(client.add_account("Iron A", "ironman"), "Super restore (4)")
    assert "craft" in methods(member)


def test_missing_prices_stay_unknown(client: Client, upstream: FakeUpstream) -> None:
    ids = item_ids(client)
    serve_prices(upstream, {ids["Rune bar"]: {"high": None, "low": 8000}})
    result = sources(client.add_account("Main A"), "Rune bar", quantity=5)
    route = route_of(result, "ge")
    assert route["price"]["instant_buy"] is None
    assert route["price"]["instant_sell"] == 8000
    assert route["total_cost_gp"] is None
    assert result["craft_vs_buy"]["buy_gp"] is None
    assert result["craft_vs_buy"]["cheaper"] is None
    assert "Rune bar" in result["craft_vs_buy"]["missing_prices"]


def test_prices_offline_is_not_an_error(client: Client) -> None:
    route = route_of(sources(client.add_account("Main A"), "Rune bar"), "ge")
    assert route["price"] is None
    assert route["total_cost_gp"] is None


def test_craft_versus_buy(client: Client, upstream: FakeUpstream) -> None:
    ids = item_ids(client)
    serve_prices(
        upstream,
        {
            ids["Rune bar"]: {"high": 9000, "low": 8000},
            ids["Runite ore"]: {"high": 3000, "low": 2900},
            ids["Luminite"]: {"high": 1000, "low": 900},
        },
    )
    versus = sources(client.add_account("Main A"), "Rune bar", quantity=2)["craft_vs_buy"]
    assert versus["buy_gp"] == 18000
    assert versus["craft_gp"] == 8000
    assert versus["cheaper"] == "craft"


def test_shops_use_the_price_the_player_pays(client: Client) -> None:
    """The wiki's "buy" and "sell" are from the shop's side of the counter."""
    result = sources(client.add_account("Iron A", "ironman"), "Pot of flour")
    chest = next(
        r for r in result["root"]["routes"] if r["evidence"]["page"] == "Culinaromancer's Chest"
    )
    assert chest["unit_cost"] == 14
    assert methods(result)[0] == "shop"


def test_hardcore_sees_unknown_risk(client: Client) -> None:
    def drop_risk(mode: str) -> dict[str, Any]:
        result = sources(client.add_account(mode[:12], mode), "Rune bar")
        # Karl has no combat data in the fixtures.
        return next(
            r["risk"]
            for r in [*result["root"]["routes"], *result["root"]["blocked_routes"]]
            if r["evidence"]["page"] == "Karl"
        )

    hardcore, regular = drop_risk("hardcore_ironman"), drop_risk("ironman")
    assert hardcore["level"] == regular["level"] == "unknown"
    assert hardcore["warn"] is True
    assert regular["warn"] is False


def test_drops_state_odds_not_kill_counts(client: Client) -> None:
    result = sources(client.add_account("Iron A", "ironman"), "Rune bar")
    drops = [r for r in result["root"]["routes"] if r["method"] == "drop"]
    assert drops
    for drop in drops:
        assert drop["is_probabilistic"] is True
        assert drop["chance"]["rarity"]
        assert drop["batches"] is None


def test_synced_skills_decide_eligibility(client: Client, upstream: FakeUpstream) -> None:
    serve_players(
        upstream,
        {
            "Low A": player_payload({"smithing": 5, "mining": 5}),
            "High A": player_payload({"smithing": 99, "mining": 99}),
        },
    )
    low, high = client.add_account("Low A", "ironman"), client.add_account("High A", "ironman")
    unsynced = route_of(sources(low, "Rune bar"), "craft")
    assert unsynced["status"] == "unknown"

    for player in (low, high):
        player.post(f"/accounts/{player.account_id}/sync")
    blocked = route_of(sources(low, "Rune bar"), "craft")
    assert blocked["status"] == "unmet"
    assert any("Smithing" in reason for reason in blocked["blocked_by"])
    assert route_of(sources(high, "Rune bar"), "craft")["status"] == "met"


def _group(client: Client, mode: str) -> str:
    return client.post("/groups", 201, name="The Bois", mode=mode)["id"]


@pytest.mark.parametrize("mode", ["group_ironman", "competitive_gim"])
def test_linked_group_shows_teammate_capability(
    client: Client, upstream: FakeUpstream, mode: str
) -> None:
    serve_players(upstream, {"Smith A": player_payload({"smithing": 99, "mining": 99})})
    group = _group(client, mode)
    linked = client.add_account("Linked A", mode, group_id=group)
    smith = client.add_account("Smith A", mode, group_id=group)
    smith.post(f"/accounts/{smith.account_id}/sync")

    result = sources(linked, "Rune bar")
    assert result["teammate_can_craft"] is True
    craft = route_of(result, "craft")
    assert [(m["rsn"], m["status"]) for m in craft["teammates"]] == [("Smith A", "met")]
    # Being able to is not the same as having delivered: this account's own status is unchanged.
    assert craft["status"] == "unknown"

    alone = sources(client.add_account("Alone A", mode), "Rune bar")
    assert alone["teammate_can_craft"] is False
    assert route_of(alone, "craft")["teammates"] == []


def test_clan_party_grants_no_trading(client: Client, upstream: FakeUpstream) -> None:
    serve_players(upstream, {"Smith A": player_payload({"smithing": 99, "mining": 99})})
    party = _group(client, "clan_party")
    iron = client.add_account("Iron A", "ironman", group_id=party)
    smith = client.add_account("Smith A", "main", group_id=party)
    smith.post(f"/accounts/{smith.account_id}/sync")
    result = sources(iron, "Rune bar")
    assert result["teammate_can_craft"] is False
    assert "ge" not in methods(result)


def test_modes_only_join_matching_groups(client: Client) -> None:
    group = _group(client, "group_ironman")
    for mode in ("main", "ironman", "competitive_gim"):
        body = {"rsn": "Nope", "account_mode": mode, "is_members": True, "group_id": group}
        client.post("/accounts", 422, **body)


def test_cycles_are_cut_not_followed(client: Client) -> None:
    services = client.http.app.state.services
    fixture = Path(__file__).parent / "fixtures" / "cycle.json"
    import_snapshot(services.knowledge, fixture, origin="test")
    result = sources(client.add_account("Iron A", "ironman"), "Test egg")
    root = result["root"]
    assert result["nodes_used"] < 5
    assert root["routes"] == []
    hen = root["blocked_routes"][0]["inputs"][0]
    egg_again = hen["blocked_routes"][0]["inputs"][0]
    assert (egg_again["item"], egg_again["state"]) == ("Test egg", "cycle")

    # Expanding a nested node on its own keeps the guard.
    expanded = sources(client.add_account("Iron B", "ironman"), "Test hen", ancestors=["Test egg"])
    assert expanded["root"]["blocked_routes"][0]["inputs"][0]["state"] == "cycle"


def test_node_budget_is_a_hard_limit(client: Client) -> None:
    services = client.http.app.state.services
    ctx = services.accounts.context(client.add_account("Iron A", "ironman").account_id)
    from rs3_workbench.core.acquisition import AcquisitionResolver

    result = AcquisitionResolver(services.knowledge).resolve(ctx, "Cheesecake", max_nodes=3)
    assert result.nodes_used == 3
    assert result.truncated is True


def test_batches_round_up_and_tools_are_reused(client: Client) -> None:
    result = sources(client.add_account("Iron A", "ironman"), "Steel bar", quantity=7)
    craft = route_of(result, "craft")
    assert craft["batches"] * craft["batch_yield"] >= 7
    assert {node["item"]: node["quantity"] for node in craft["inputs"]}["Iron ore"] == 7
