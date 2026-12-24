"""Gate 3: clients don't affect each other, and exactly one player wins a claim."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from tests.fakes import Client, add_shared


def test_two_clients_use_two_characters_at_once(client: Client) -> None:
    desktop, phone = client.add_account("Desk A"), client.add_account("Phone A", "ironman")
    desktop_run = desktop.post("/runs", 201, title="Desktop run", steps=["One"])
    phone_run = phone.post("/runs", 201, title="Phone run", steps=["One"])

    assert desktop.get(f"/runs/{desktop_run['id']}")["status"] == "active"
    assert [r["id"] for r in desktop.get("/runs")] == [desktop_run["id"]]
    assert [r["id"] for r in phone.get("/runs")] == [phone_run["id"]]
    assert not any("active" in key for key in client.get("/accounts")[0])


def test_requests_must_name_a_character(client: Client) -> None:
    assert client.http.get("/api/runs").status_code == 422
    client.get("/runs", 404, account_id="nobody")


def test_teammates_see_group_things_only(team: tuple[Client, Client]) -> None:
    a, b = team
    private = a.post("/runs", 201, title="My secret")
    a.post("/wishlist", 201, item_name="Private item")
    add_shared(a, "Shared item")

    assert b.get("/runs") == []
    b.get(f"/runs/{private['id']}", 404)
    b.post(f"/runs/{private['id']}/finish", 404, expected_version=private["version"])
    assert [i["item_name"] for i in b.get("/wishlist")] == ["Shared item"]


def test_concurrent_claim_has_one_winner(team: tuple[Client, Client]) -> None:
    a, b = team
    for attempt in range(10):
        item = add_shared(a, f"Item {attempt}")
        gate = Barrier(2)

        def claim(player: Client, item_id: str = item["id"], gate: Barrier = gate) -> int:
            gate.wait()
            return player.http.post(
                f"/api/wishlist/{item_id}/claim", params={"account_id": player.account_id}
            ).status_code

        with ThreadPoolExecutor(2) as pool:
            codes = list(pool.map(claim, (a, b)))
        assert sorted(codes) == [200, 409]
        winner = (a, b)[codes.index(200)]
        (stored,) = [i for i in b.get("/wishlist") if i["id"] == item["id"]]
        assert stored["claimed_by_account_id"] == winner.account_id


def test_claim_can_be_released_only_by_its_owner(team: tuple[Client, Client]) -> None:
    a, b = team
    item = add_shared(a, "Rune bar")
    a.post(f"/wishlist/{item['id']}/claim")
    error = b.post(f"/wishlist/{item['id']}/claim", 409)["error"]
    assert "Player A" in error["message"]
    b.post(f"/wishlist/{item['id']}/release", 409)
    a.post(f"/wishlist/{item['id']}/release")
    assert b.post(f"/wishlist/{item['id']}/claim")["claimed_by_rsn"] == "Player B"


def test_leaving_the_group_gives_up_claims(team: tuple[Client, Client]) -> None:
    a, b = team
    item = add_shared(a, "Rune bar")
    b.post(f"/wishlist/{item['id']}/claim")
    b.request("PATCH", f"/accounts/{b.account_id}", json={"group_id": None})
    assert a.get("/wishlist")[0]["claimed_by_account_id"] is None
    assert b.get("/wishlist") == []


def test_wishlist_edits_are_version_checked(team: tuple[Client, Client]) -> None:
    a, b = team
    item = add_shared(a, "Rune bar")
    path, params = f"/wishlist/{item['id']}", {"expected_version": item["version"]}
    a.request("PATCH", path, params=params, json={"quantity": 5})
    b.request("PATCH", path, 409, params=params, json={"quantity": 9})
    b.request("DELETE", path, 409, params=params)


def test_personal_items_cannot_be_claimed(client: Client) -> None:
    player = client.add_account("Main A")
    item = player.post("/wishlist", 201, item_name="Rune bar")
    player.post(f"/wishlist/{item['id']}/claim", 422)
    player.post("/wishlist", 422, item_name="Rune bar", owner_type="group")
    shared = {"item_name": "Rune bar", "owner_type": "group", "group_id": "nobody's"}
    player.post("/wishlist", 409, **shared)
