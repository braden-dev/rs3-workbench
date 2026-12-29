"""P1: undo answers only for the actor's own action, and puts back exactly what was there."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from rs3_workbench.config import REPO_ROOT
from rs3_workbench.db.connection import Database, open_workspace
from rs3_workbench.db.migrations import load_migrations
from tests.fakes import Client, ScriptedModel, propose, undo


def wish(player: Client, proposal_id: str, item: str) -> dict[str, Any]:
    return {
        "id": proposal_id,
        "proposal_type": "add_wishlist_item",
        "payload": {"item_name": item, "quantity": 1, "note": "", "owner_type": "account"},
        "summary": "",
        "account_id": player.account_id,
        "expected_version": None,
    }


def names(player: Client) -> list[str]:
    return [item["item_name"] for item in player.get("/wishlist")]


def test_keys_that_look_alike_never_meet(client: Client) -> None:
    alice, bob = client.add_account("Alice RS"), client.add_account("Bob RS")
    # The old scheme stored Alice's undo of "x" under "undo:x", which was also Bob's apply.
    first = alice.post("/proposals/apply", **wish(alice, "x", "Rune bar"))
    secret = bob.post("/proposals/apply", **wish(bob, "undo:x", "Steel bar"))

    undone = undo(alice, first)
    assert undone["replayed"] is False
    assert undone["wishlist_item_id"] != secret["wishlist_item_id"]
    assert "Steel bar" not in json.dumps(undone)
    assert (names(alice), names(bob)) == ([], ["Steel bar"])


def test_the_same_id_belongs_to_each_actor_separately(client: Client) -> None:
    alice, bob = client.add_account("Alice RS"), client.add_account("Bob RS")
    first = alice.post("/proposals/apply", **wish(alice, "same", "Rune bar"))
    undo(bob, first, 404)  # Bob has applied nothing yet
    second = bob.post("/proposals/apply", **wish(bob, "same", "Steel bar"))
    assert second["replayed"] is False
    # Neither replay reports the other's result.
    for player, proposal, result in (
        (alice, wish(alice, "same", "Rune bar"), first),
        (bob, wish(bob, "same", "Steel bar"), second),
    ):
        assert player.post("/proposals/apply", **proposal) == {**result, "replayed": True}
    undo(alice, first)
    assert (names(alice), names(bob)) == ([], ["Steel bar"])


def start_run(player: Client) -> dict[str, Any]:
    return player.post("/runs", 201, title="Plan", steps=["One", "Two", "Three", "Four"])


def tick(player: Client, run: dict[str, Any], index: int, checked: bool = True) -> dict[str, Any]:
    return player.put(
        f"/runs/{run['id']}/steps/{run['steps'][index]['id']}",
        checked=checked,
        expected_version=run["version"],
    )


def progress(run: dict[str, Any]) -> tuple[Any, ...]:
    return run["active_step_id"], [(s["checked"], s["checked_at"]) for s in run["steps"]]


def test_undoing_a_tick_that_was_already_there_keeps_it(
    player: Client, model: ScriptedModel
) -> None:
    run = tick(player, start_run(player), 0)
    payload = {"step_id": run["steps"][0]["id"]}
    proposal = propose(player, model, "set_step_checked", payload)
    applied = player.post("/proposals/apply", **proposal)
    undo(player, applied)
    after = player.get(f"/runs/{run['id']}")
    assert after["steps"][0]["checked"] is True
    assert progress(after) == progress(run)


def test_undo_returns_the_cursor_to_where_it_was(player: Client, model: ScriptedModel) -> None:
    run = start_run(player)
    run = player.put(
        f"/runs/{run['id']}/active-step",
        step_id=run["steps"][2]["id"],
        expected_version=run["version"],
    )
    proposal = propose(player, model, "set_step_checked", {"step_id": run["steps"][2]["id"]})
    applied = player.post("/proposals/apply", **proposal)
    changed = player.get(f"/runs/{run['id']}")
    assert changed["active_step_id"] != run["active_step_id"]
    undo(player, applied)
    assert progress(player.get(f"/runs/{run['id']}")) == progress(run)


@pytest.mark.parametrize("kind", ["set_step_checked", "add_pin", "push_detour"])
def test_undo_refuses_to_run_over_a_later_edit(
    player: Client, model: ScriptedModel, kind: str
) -> None:
    run = start_run(player)
    payload = {
        "set_step_checked": {"step_id": run["steps"][0]["id"]},
        "add_pin": {"text": "Bring logs"},
        "push_detour": {"title": "Get logs", "steps": ["Chop"]},
    }[kind]
    applied = player.post("/proposals/apply", **propose(player, model, kind, payload))
    target = player.get(f"/runs/{applied['run_id']}")
    edited = tick(player, target, 0, checked=not target["steps"][0]["checked"])

    assert undo(player, applied, 409)["error"]["code"] == "stale_version"
    # Claiming the newest version, as the client used to, is no way around it.
    undo(player, {**applied, "post_apply_version": edited["version"]}, 409)
    assert player.get(f"/runs/{applied['run_id']}") == edited


def test_undo_refuses_an_item_that_was_edited(player: Client, model: ScriptedModel) -> None:
    payload = {"item_name": "Rune bar"}
    applied = player.post(
        "/proposals/apply", **propose(player, model, "add_wishlist_item", payload)
    )
    player.request(
        "PATCH",
        f"/wishlist/{applied['wishlist_item_id']}",
        params={"expected_version": applied["post_apply_version"]},
        json={"quantity": 50},
    )
    undo(player, applied, 409)
    assert player.get("/wishlist")[0]["quantity"] == 50


def test_the_client_sends_the_version_it_was_given() -> None:
    source = (REPO_ROOT / "apps/web/src/features/chat/Proposal.tsx").read_text()
    assert "undoVersion = last?.post_apply_version" in source
    assert "undo.mutate(undoVersion)" in source
    # Nothing looks up the latest version first.
    assert "fetchQuery" not in source
    assert "expected_version" not in source


def test_existing_workspaces_are_upgraded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "workspace.db"
    original = load_migrations("workspace")[:1]
    with monkeypatch.context() as patch:
        patch.setattr("rs3_workbench.db.connection.load_migrations", lambda _name: original)
        old = Database("workspace", path)
        old.open()
        with old.write() as conn:
            conn.execute("INSERT INTO groups VALUES ('g', 'Bois', 'clan_party', 0, 'now')")
            conn.execute(
                "INSERT INTO accounts (id, rsn, account_mode, is_members, created_at)"
                " VALUES ('gone', 'Gone', 'main', 1, 'now')"
            )
            conn.execute(
                "INSERT INTO wishlist_items (id, owner_type, owner_id, item_name, quantity, note,"
                " completed, claimed_by_account_id, claimed_at, created_at)"
                " VALUES ('w', 'group', 'g', 'Rune bar', 1, '', 1, 'gone', 'now', 'now')"
            )
        old.close()

    db = open_workspace(path)
    with db.read() as conn:
        keys = conn.execute(
            "SELECT name FROM pragma_table_info('proposal_executions') WHERE pk ORDER BY pk"
        )
        assert [row[0] for row in keys] == ["actor_account_id", "proposal_id", "operation"]
        item = conn.execute("SELECT * FROM wishlist_items").fetchone()
        assert (item["item_name"], item["claimed_by_account_id"]) == ("Rune bar", None)
    db.close()
    (backup,) = (tmp_path / "backups").iterdir()
    with closing(sqlite3.connect(backup)) as copy:
        assert copy.execute("SELECT claimed_by_account_id FROM wishlist_items").fetchone() == (
            "gone",
        )
