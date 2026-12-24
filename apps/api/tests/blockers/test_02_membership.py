"""P1: group membership counts at the moment of writing, not when the request arrived."""

import json
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

from rs3_workbench.core.accounts import AccountContext, AccountStore
from rs3_workbench.errors import ConflictError, NotFoundError
from rs3_workbench.modules.items.wishlist import WishlistChanges, WishlistDraft, WishlistStore
from tests.fakes import Client, ScriptedModel, add_shared, propose


def move(player: Client, group_id: str | None) -> None:
    player.request("PATCH", f"/accounts/{player.account_id}", json={"group_id": group_id})


def context_of(player: Client) -> AccountContext:
    """What a request that has just been let in is holding."""
    return player.http.app.state.services.accounts.context(player.account_id)


def test_a_context_from_before_leaving_grants_nothing(team: tuple[Client, Client]) -> None:
    a, b = team
    item, claimed = add_shared(a, "Rune bar"), add_shared(a, "Steel bar")
    b.post(f"/wishlist/{claimed['id']}/claim")
    stale = context_of(b)
    group = stale.account.group_id
    move(b, None)
    before = a.get("/wishlist")

    wishlist = WishlistStore(b.http.app.state.services.workspace)
    attempts: list[Callable[[], Any]] = [
        lambda: wishlist.claim(stale, item["id"]),
        lambda: wishlist.release(stale, claimed["id"]),
        lambda: wishlist.update(
            stale, item["id"], WishlistChanges(completed=True), item["version"]
        ),
        lambda: wishlist.delete(stale, item["id"], item["version"]),
        lambda: wishlist.add(
            stale, WishlistDraft(item_name="Late", owner_type="group", group_id=group)
        ),
    ]
    for attempt in attempts:
        with pytest.raises((NotFoundError, ConflictError)):
            attempt()
    assert a.get("/wishlist") == before


def test_a_member_taken_out_does_not_see_what_was_added_since(team: tuple[Client, Client]) -> None:
    a, b = team
    add_shared(a, "Before")
    stale = context_of(b)
    wishlist = WishlistStore(b.http.app.state.services.workspace)
    own = b.post("/wishlist", 201, item_name="My own")
    assert len(wishlist.list_items(stale)) == 2
    move(b, None)
    add_shared(a, "After")
    # The request was let in while Player B was still a member, and gets to the list only now.
    assert [item.id for item in wishlist.list_items(stale)] == [own["id"]]


def test_naming_a_former_group_does_not_restore_membership(
    boot: Callable[..., Client], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A player repeats their group in a change, and is taken out of it while that is under way."""
    people = {
        "principals": [
            {"id": "admin", "is_admin": True, "token_sha256": sha256(b"admin").hexdigest()},
            {"id": "bob", "accounts": ["Bob"], "token_sha256": sha256(b"bob").hexdigest()},
        ]
    }
    file = tmp_path / "principals.json"
    file.write_text(json.dumps(people))
    server = boot(mode="server", published_host="0.0.0.0", principals_file=file)
    admin = server.with_token("admin")
    group = admin.post("/groups", 201, name="Bois", mode="group_ironman")["id"]
    bob_id = admin.add_account("Bob", "group_ironman", group_id=group).account_id
    bob = server.with_token("bob").as_account(bob_id)
    path = f"/accounts/{bob_id}"
    repeated = {"group_id": group, "is_members": False}
    assert bob.request("PATCH", path, json=repeated)["group_id"] == group  # while they're in it

    genuine = AccountStore.update

    def interrupted(self: AccountStore, account_id: str, *args: Any, **kwargs: Any) -> Any:
        """The request has been let in; an administrator's change is committed first."""
        genuine(self, account_id, {"group_id": None}, may_join_groups=True)
        return genuine(self, account_id, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(AccountStore, "update", interrupted)
        bob.request("PATCH", path, 403, json={**repeated, "is_members": True})
    (account,) = bob.get("/accounts")
    assert (account["group_id"], account["is_members"]) == (None, False)  # all of it was refused
    assert bob.get("/groups") == []


def test_adding_names_the_group_it_was_meant_for(team: tuple[Client, Client]) -> None:
    a, b = team
    old = context_of(b).account.group_id
    new = b.post("/groups", 201, name="Others", mode="group_ironman")["id"]
    move(b, new)
    draft = {"item_name": "Rune bar", "owner_type": "group"}
    b.post("/wishlist", 409, group_id=old, **draft)
    b.post("/wishlist", 422, **draft)  # not naming one isn't a way around it
    assert a.get("/wishlist") == b.get("/wishlist") == []
    b.post("/wishlist", 201, group_id=new, **draft)
    assert len(b.get("/wishlist")) == 1


def test_a_suggestion_for_one_group_never_lands_in_another(
    player: Client, model: ScriptedModel
) -> None:
    first = player.post("/groups", 201, name="First", mode="clan_party")["id"]
    second = player.post("/groups", 201, name="Second", mode="clan_party")["id"]
    move(player, first)
    payload = {"item_name": "Rune bar", "owner_type": "group"}
    proposal = propose(player, model, "add_wishlist_item", payload)
    assert proposal["payload"]["group_id"] == first
    assert "First" in proposal["summary"]

    move(player, second)
    player.post("/proposals/apply", 409, **proposal)
    assert player.get("/wishlist") == []
    # Dropping the group from the payload doesn't redirect it either.
    unbound = {**proposal["payload"], "group_id": None}
    response = player.http.post(
        "/api/proposals/apply",
        params={"account_id": player.account_id},
        json={**proposal, "payload": unbound},
    )
    assert response.status_code == 422
    move(player, first)
    player.post("/proposals/apply", **proposal)
    assert len(player.get("/wishlist")) == 1


@pytest.mark.parametrize("how", ["leaves", "is deleted"])
def test_departed_claims_do_not_survive_completion_and_reopening(
    team: tuple[Client, Client], how: str
) -> None:
    a, b = team
    item = add_shared(a, "Rune bar")
    path = f"/wishlist/{item['id']}"

    def set_completed(completed: bool) -> Any:
        (now,) = a.get("/wishlist")
        return a.request(
            "PATCH",
            path,
            params={"expected_version": now["version"]},
            json={"completed": completed},
        )

    b.post(f"{path}/claim")
    set_completed(True)
    if how == "leaves":
        move(b, None)
    else:
        b.request("DELETE", f"/accounts/{b.account_id}", 204)
    reopened = set_completed(False)
    assert (reopened["claimed_by_account_id"], reopened["claimed_by_rsn"]) == (None, None)
    assert a.post(f"{path}/claim")["claimed_by_rsn"] == "Player A"


def test_reopening_clears_a_claim_stranded_by_an_older_version(
    team: tuple[Client, Client],
) -> None:
    a, b = team
    item = add_shared(a, "Rune bar")
    b.post(f"/wishlist/{item['id']}/claim")
    with a.http.app.state.services.workspace.write() as conn:
        conn.execute("UPDATE wishlist_items SET completed = 1")
        conn.execute("UPDATE accounts SET group_id = NULL WHERE id = ?", (b.account_id,))
    (stranded,) = a.get("/wishlist")
    reopened = a.request(
        "PATCH",
        f"/wishlist/{item['id']}",
        params={"expected_version": stranded["version"]},
        json={"completed": False},
    )
    assert reopened["claimed_by_account_id"] is None
