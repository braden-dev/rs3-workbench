"""Gate 2: eligibility and ranking for every kind of account."""

import json
from pathlib import Path
from typing import Any

import pytest

from rs3_workbench.config import REPO_ROOT
from rs3_workbench.curated import read_gather_sources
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


def add_drops(client: Client, tmp_path: Path, item: str, *drops: dict[str, Any]) -> None:
    """More sources of an item, as the wiki's drop tables have them."""
    rows = [
        {
            "page_name": drop["Dropped from"].partition("#")[0],
            "item_name": item,
            "drop_json": json.dumps({"Rarity": "1/100", "Drop Quantity": "1", **drop}),
        }
        for drop in drops
    ]
    snapshot = tmp_path / "drops.json"
    snapshot.write_text(json.dumps({"dropsline": rows}))
    import_snapshot(client.http.app.state.services.knowledge, snapshot, origin="test")


def drops_of(result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    root = result["root"]
    routes = [*root["routes"], *root["blocked_routes"]]
    return {r["evidence"]["page"]: r for r in routes if r["method"] == "drop"}


def test_hardcore_sees_unknown_risk(client: Client, tmp_path: Path) -> None:
    add_drops(client, tmp_path, "Rune bar", {"Dropped from": "Stranger", "Drop type": ["combat"]})

    def drop_risk(mode: str) -> dict[str, Any]:
        result = sources(client.add_account(mode[:12], mode), "Rune bar")
        return drops_of(result)["Stranger"]["risk"]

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
    assert result["teammate_can_craft"] is False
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


def test_what_was_removed_from_the_game_is_no_source(client: Client, tmp_path: Path) -> None:
    kill = {"Drop type": ["combat"]}
    names = ["WildyWyrm (2011, historical)", "Orc (historical)", "Test box#Historical (F2P)"]
    add_drops(
        client,
        tmp_path,
        "Runite ore",
        *({"Dropped from": name, **kill} for name in names),
        {"Dropped from": "Historical society", **kill},
    )
    found = drops_of(sources(client.add_account("Iron A", "ironman"), "Runite ore"))
    assert "Historical society" in found
    assert not any("historical)" in page or page == "Test box" for page in found)


def test_a_rock_is_listed_once_and_as_gathering(client: Client, tmp_path: Path) -> None:
    mined = {"Drop type": ["mining"], "Drop level": [[50]], "Rarity": "Always"}
    add_drops(
        client,
        tmp_path,
        "Runite ore",
        {"Dropped from": "Runite rock", **mined},
        {"Dropped from": "Lucky chest", "Drop type": ["thieving"], "Rarity": "1/2"},
        {"Dropped from": "Divine runite rock", **mined},
    )
    result = sources(client.add_account("Iron A", "ironman"), "Runite ore")
    routes = result["root"]["routes"]
    assert [r["method"] for r in routes if r["evidence"]["page"] == "Runite rock"] == ["gather"]
    pages = [r["evidence"]["page"] for r in routes]
    assert pages.index("Runite rock") < pages.index("Divine runite rock")
    # What it always gives comes before what takes luck.
    assert pages.index("Divine runite rock") < pages.index("Lucky chest")
    divine = drops_of(result)["Divine runite rock"]
    assert divine["drop_kind"] == "gathering"
    assert divine["risk"] == {"level": "none_known", "reasons": [], "warn": False}
    assert [r["label"] for r in divine["requirements"] if r["kind"] == "skill"] == ["50 Mining"]


@pytest.mark.parametrize(
    ("source", "drop", "kind", "risk"),
    [
        ("Oak", {"Drop type": ["woodcutting"]}, "gathering", "none_known"),
        ("Bakery stall", {"Drop type": ["thieving"]}, "loot", "none_known"),
        ("Kingly impling jar", {"Drop type": ["reward"]}, "loot", "none_known"),
        ("Bookcase", {"Drop type": ["Search"]}, "loot", "none_known"),
        ("Altar", {"Drop type": ["runecrafting", "mining"]}, "gathering", "none_known"),
        # Kinds that nobody here has heard of, or that could well be a fight.
        ("Oddity", {"Drop type": ["ritual"]}, None, "unknown"),
        ("Oddity", {"Drop type": ["mining", "ambush"]}, None, "unknown"),
        ("Oddity", {"Drop type": ["reward", ""]}, None, "unknown"),
        ("Oddity", {"Drop type": ["necromancy"], "Drop level": [[60]]}, None, "unknown"),
        # Rows from before the wiki said what kind they are.
        ("Divine bubble", {}, "loot", "none_known"),
        ("Metamorphic geode", {}, "loot", "none_known"),
        ("Fishing spot", {}, "loot", "none_known"),
        ("Chest (Dorgesh-Kaan)", {}, "loot", "none_known"),
        ("Rock crab", {}, None, "unknown"),
        ("Living rock (monster)", {}, None, "unknown"),
        ("Stranger", {"Drop type": ["combat"]}, "combat", "unknown"),
        ("Stranger", {"Drop type": ["mining", "combat"]}, "combat", "unknown"),
        ("Wilderness crate", {"Drop type": ["reward"]}, "loot", "dangerous"),
    ],
)
def test_only_a_fight_or_the_wilderness_is_a_risk(
    client: Client, tmp_path: Path, source: str, drop: dict[str, Any], kind: str | None, risk: str
) -> None:
    add_drops(client, tmp_path, "Test egg", {"Dropped from": source, **drop})
    route = drops_of(sources(client.add_account("Hard A", "hardcore_ironman"), "Test egg"))[source]
    assert (route["drop_kind"], route["risk"]["level"]) == (kind, risk)
    assert route["risk"]["warn"] is (risk != "none_known")


def test_gathering_says_where(client: Client) -> None:
    player = client.add_account("Iron A", "ironman")
    runite = route_of(sources(player, "Runite ore"), "gather")
    assert "Mining Guild (60 Mining)" in runite["locations"]
    # The mine there has had only luminite since the rework of Mining.
    assert not any("Keldagrim" in place for place in runite["locations"])
    assert any(
        "Keldagrim" in p for p in route_of(sources(player, "Luminite"), "gather")["locations"]
    )


GATHERED = [
    *("Copper ore", "Tin ore", "Iron ore", "Coal", "Mithril ore", "Adamantite ore", "Luminite"),
    *("Runite ore", "Orichalcite ore", "Drakolith", "Necrite ore", "Phasmatite", "Banite ore"),
    *("Light animica", "Dark animica"),
    *("Logs", "Oak logs", "Willow logs", "Maple logs", "Yew logs", "Magic logs"),
]


def test_every_gathering_place_can_be_travelled_to(client: Client) -> None:
    listed = {s.item: s.locations for s in read_gather_sources(REPO_ROOT / "docs/gathering.yaml")}
    assert [item for item in GATHERED if not listed.get(item)] == []
    player = client.add_account("Iron A", "ironman")
    places = {place for locations in listed.values() for place in locations}
    assert [p for p in sorted(places) if not player.get("/travel", q=p)] == []


@pytest.mark.parametrize("mode", ALL_MODES)
def test_safe_drakolith_first_even_when_the_wilderness_sorts_first(
    client: Client, mode: str
) -> None:
    with client.http.app.state.services.knowledge.write() as conn:
        conn.execute("""INSERT INTO resource_nodes
            (source_page,item_name,item_key,location,skill,level,league_region,is_inside,map_id,plane)
            VALUES ('Drakolith rock','Drakolith','drakolith','Wilderness (level 14) volcano mine',
                    'Mining',60,'Wilderness',1,28,0)""")
    root = sources(client.add_account("Miner", mode), "Drakolith")["root"]
    safe, wild = [route for route in root["routes"] if route["method"] == "gather"]
    assert safe["locations"][0].startswith("Tai Bwo Wannai")
    assert wild["risk"]["level"] == "dangerous"
    assert wild["risk"]["warn"] is (mode == "hardcore_ironman")
    assert all(
        any(r["label"] == "60 Mining" for r in route["requirements"]) for route in (safe, wild)
    )


@pytest.mark.parametrize(("level", "locked"), [(59, True), (60, False)])
def test_drakolith_teammate_only_for_missing_unlocks(
    client: Client, upstream: FakeUpstream, tmp_path: Path, level: int, locked: bool
) -> None:
    recipe = {
        "outputs": [{"page": "Drakolith", "name": "Drakolith", "quantity": "1"}],
        "skills": [{"name": "Divination", "level": "60"}],
        "materials": [{"name": "Test energy", "quantity": "1"}],
    }
    snapshot = tmp_path / "transmutation.json"
    snapshot.write_text(
        json.dumps({"recipe": [{"page_name": "Drakolith", "production_json": json.dumps(recipe)}]})
    )
    import_snapshot(client.http.app.state.services.knowledge, snapshot, origin="test")
    group = _group(client, "group_ironman")
    serve_players(
        upstream,
        {
            "Miner": player_payload({"mining": level, "divination": level}),
            "Mate": player_payload({"mining": 93, "divination": 83}),
        },
    )
    miner = client.add_account("Miner", "group_ironman", group_id=group)
    mate = client.add_account("Mate", "group_ironman", group_id=group)
    for player in (miner, mate):
        player.post(f"/accounts/{player.account_id}/sync")
    result = sources(miner, "Drakolith")
    assert result["teammate_can_craft"] is locked
    for method, skill in [("gather", "Mining"), ("craft", "Divination")]:
        route = route_of(result, method)
        assert (route in result["root"]["blocked_routes"]) is locked
        assert route["blocked_by"] == ([f"60 {skill} (you have 59)"] if locked else [])
        if locked:
            assert [m["rsn"] for m in route["teammates"]] == ["Mate"]
