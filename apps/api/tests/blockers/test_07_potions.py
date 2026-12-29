"""P1: a three-dose flask isn't a four-dose one."""

import json
from pathlib import Path
from typing import Any

import pytest

from rs3_workbench.sync.seed import import_snapshot
from tests.fakes import Client, FakeUpstream, player_payload, serve_players, serve_prices

POTION = {1: 3030, 2: 3028, 3: 3026, 4: 3024}


def look_up(player: Client, item: str, **params: Any) -> dict[str, Any]:
    return player.get("/items/acquisition", item=item, **params)


def crafts(result: dict[str, Any]) -> list[dict[str, Any]]:
    root = result["root"]
    return [r for r in [*root["routes"], *root["blocked_routes"]] if r["method"] == "craft"]


@pytest.mark.parametrize(
    ("doses", "wanted", "batches"),
    [
        (4, 3, 4),  # twelve doses: the reported case, which used to come out as three
        (4, 1, 2),  # four doses don't come in threes, so round up
        (4, 2, 3),
        (3, 5, 5),  # what the recipe makes: nothing to convert
        (2, 3, 2),
        (1, 1, 1),
        (1, 4, 2),
    ],
)
def test_batches_cover_the_doses_asked_for(
    client: Client, doses: int, wanted: int, batches: int
) -> None:
    result = look_up(
        client.add_account("Iron A", "ironman"), f"Super restore ({doses})", quantity=wanted
    )
    (route,) = crafts(result)
    assert route["output_name"] == "Super restore (3)"
    assert route["batches"] == batches
    assert batches * 3 >= wanted * doses > (batches - 1) * 3
    needed = {node["item"]: node["quantity"] for node in route["inputs"]}
    assert needed["Snapdragon potion (unfinished)"] == batches
    if doses == 3:
        assert route["conversion"] is None
    else:
        assert route["conversion"] == {
            "from_item": "Super restore (3)",
            "from_doses": 3,
            "to_doses": doses,
            "from_quantity": batches,
        }
        assert any("decant" in note for note in route["notes"])


def test_prices_follow_the_rounded_batches(client: Client, upstream: FakeUpstream) -> None:
    materials = ("Snapdragon potion (unfinished)", "Red spiders' eggs")
    with client.http.app.state.services.knowledge.write() as conn:
        for number, name in enumerate(materials):  # not among the bundled items
            conn.execute("DELETE FROM items WHERE item_name = ?", (name,))
            conn.execute(
                "INSERT INTO items (page_name, item_name, item_ids_json, tradeable, source_hash)"
                " VALUES (?, ?, ?, 1, '')",
                (name, name, json.dumps([910_000 + number])),
            )
    prices = {POTION[4]: 1000, POTION[3]: 1, 910_000: 150, 910_001: 50}
    serve_prices(upstream, {item: {"high": gp, "low": gp} for item, gp in prices.items()})
    result = look_up(client.add_account("Main A"), "Super restore (4)", quantity=3)
    versus = result["craft_vs_buy"]
    # Four batches at 200, against three of the four-dose flask. The three-dose one is far
    # cheaper here, and is not what was asked for.
    assert (versus["craft_gp"], versus["buy_gp"]) == (800, 3000)
    exchange = next(r for r in result["root"]["routes"] if r["method"] == "ge")
    assert exchange["total_cost_gp"] == 3000


def _import(client: Client, tmp_path: Path, *outputs: tuple[str, str], skill: str) -> None:
    """Two variants on one page, and recipes that each make one of them."""
    page = "Test amulet"
    items = [
        {
            "page_name": page,
            "item_name": f"{page} ({n})",
            "version_anchor": f"({n})",
            "item_id": [900_000 + n],
            "tradeable": True,
        }
        for n in (3, 4)
    ]
    recipes = [
        {
            "page_name": page,
            "production_json": json.dumps(
                {
                    "outputs": [{"page": page, "name": name, "quantity": "1"}],
                    "materials": [{"name": material, "page": material, "quantity": "1"}],
                    "skills": [{"name": skill, "level": "10"}],
                }
            ),
        }
        for name, material in outputs
    ]
    path = tmp_path / "variants.json"
    path.write_text(json.dumps({"infobox_item": items, "recipe": recipes}))
    import_snapshot(client.http.app.state.services.knowledge, path, origin="test")


def test_charges_are_not_doses(client: Client, tmp_path: Path) -> None:
    """Jewellery is numbered the same way, but can't be decanted."""
    _import(client, tmp_path, ("Test amulet (4)", "Rune bar"), skill="Crafting")
    iron = client.add_account("Iron A", "ironman")
    assert crafts(look_up(iron, "Test amulet (3)")) == []
    (exact,) = crafts(look_up(iron, "Test amulet (4)"))
    assert exact["conversion"] is None


def test_the_other_variant_claims_nothing(
    client: Client, upstream: FakeUpstream, tmp_path: Path
) -> None:
    """Neither the price comparison nor a teammate's ability may come from its recipe."""
    _import(client, tmp_path, ("Test amulet (4)", "Rune bar"), skill="Crafting")
    serve_prices(upstream, {900_003: {"high": 10, "low": 9}, 900_004: {"high": 10, "low": 9}})
    main = client.add_account("Main A")
    assert (look_up(main, "Test amulet (3)")["craft_vs_buy"] or {}).get("craft_gp") is None

    serve_players(
        upstream,
        {"Mate A": player_payload({"crafting": 99}), "Asker A": player_payload({"crafting": 5})},
    )
    group = client.post("/groups", 201, name="Bois", mode="group_ironman")["id"]
    asker = client.add_account("Asker A", "group_ironman", group_id=group)
    mate = client.add_account("Mate A", "group_ironman", group_id=group)
    asker.post(f"/accounts/{asker.account_id}/sync")
    mate.post(f"/accounts/{mate.account_id}/sync")
    assert look_up(asker, "Test amulet (4)")["teammate_can_craft"] is True
    assert look_up(asker, "Test amulet (3)")["teammate_can_craft"] is False


def test_each_variant_uses_its_own_recipe(client: Client, tmp_path: Path) -> None:
    _import(
        client,
        tmp_path,
        ("Test amulet (3)", "Steel bar"),
        ("Test amulet (4)", "Rune bar"),
        skill="Herblore",
    )
    iron = client.add_account("Iron A", "ironman")
    for doses, material in ((3, "Steel bar"), (4, "Rune bar")):
        found = crafts(look_up(iron, f"Test amulet ({doses})"))
        exact = [r for r in found if r["conversion"] is None]
        assert [r["inputs"][0]["item"] for r in exact] == [material]
