import json
from contextlib import closing
from time import perf_counter

import pytest

from rs3_workbench.db.connection import connect_writer
from rs3_workbench.db.migrations import apply_migrations, load_migrations
from rs3_workbench.llm.grounding import FULLY_WITHHELD, PARTLY_WITHHELD, ground
from rs3_workbench.llm.tool_registry import EvidenceCard, _compact_schema
from rs3_workbench.modules.notes.models import NoteDraft
from rs3_workbench.modules.notes.tools import _without_citations
from tests.blockers.test_01_access import People, entry, write_principals
from tests.fakes import chat, propose, undo

TASK = {"kind": "text", "label": "Bake cake"}
CHEF = "Chef's Assistant"


def test_upgrade_and_cascade(tmp_path):
    with closing(connect_writer(tmp_path / "old.db")) as conn:
        migrations = load_migrations("workspace")
        apply_migrations(conn, migrations[:7])
        conn.execute("""INSERT INTO runs(id,owner_type,owner_id,module_id,
                        title,status,created_at,updated_at)
                    VALUES ('r','account','a','core','Preserved','active','t','t')""")
        apply_migrations(conn, migrations)
        assert conn.execute("SELECT title FROM runs").fetchone()[0] == "Preserved"
        assert not conn.execute("SELECT 1 FROM notes").fetchall()


def test_owner_deletion(player):
    player.post("/notes", 201, title="A", body_md="[[skill:Mining]]", steps=[TASK])
    player.request("DELETE", f"/accounts/{player.account_id}", 204)
    with player.http.app.state.services.workspace.read() as conn:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        for table in ("notes", "note_steps", "note_links"):
            assert not conn.execute(f"SELECT * FROM {table}").fetchall()


def patch(player, path, version, status=200, **values):
    return player.request("PATCH", path, status, json={"expected_version": version, **values})


def sub(nid):
    return {"kind": "note", "label": "Old", "target_key": nid}


def test_references_versions_and_atomic_cycles(player):
    a = player.post("/notes", 201, title="First")["id"]
    b = player.post("/notes", 201, title="Second", body_md=f"[[note:{a}|Old]]", steps=[sub(a)])[
        "id"
    ]
    c = player.post("/notes", 201, title="Third", steps=[sub(b)])["id"]
    path = f"/notes/{a}"
    assert player.get(path)["backlinks"] == [{"id": b, "title": "Second"}]
    assert player.get(f"/notes/{b}")["steps"][0]["manual"]
    for target in (a, c):
        player.post(path + "/steps", 422, expected_version=1, **sub(target))
    assert player.get(path)["version"] == 1
    patch(player, path, 1, title="New")
    patch(player, path, 1, 409, title="Stale")
    player.post(path + "/steps", 201, expected_version=2, checked=True, **TASK)
    assert player.get(f"/notes/{c}")["done_count"] == 1
    second = player.get(f"/notes/{b}")
    assert second["links"][0]["token"] == f"[[note:{a}|Old]]"
    assert second["links"][0]["label"] == second["steps"][0]["label"] == "New"
    patch(player, f"/notes/{b}", 1, archived=True, body_md="")
    assert not player.get("/notes", q="Second")
    assert player.get("/notes", include_archived=True, q="Second")[0]["archived"]
    player.request("DELETE", path, 204, params={"expected_version": 3})
    assert player.get(f"/notes/{b}")["steps"][0]["status"] == "unknown"


def test_wishlist_and_order(player):
    item = {"kind": "item", "label": "Milk", "target_key": "Bucket of milk"}
    n = player.post("/notes", 201, title="Bake", steps=[item, TASK])
    path = "/notes/" + n["id"] + "/steps"
    i, t = [s["id"] for s in n["steps"]]
    assert not player.get("/wishlist")
    player.put(path + "/reorder", 422, step_ids=[t, t], expected_version=1)
    n = player.put(path + "/reorder", step_ids=[t, i], expected_version=1)
    assert n["do_next"]["id"] == t
    n = patch(player, path + "/" + i, 2, add_to_wishlist=True)
    wish = "/wishlist/" + n["steps"][1]["wishlist_item_id"]
    player.request("PATCH", wish, params={"expected_version": 1}, json={"completed": True})
    assert player.get("/notes")[0]["done_count"] == 1
    player.request("DELETE", wish, 204, params={"expected_version": 2})
    assert player.get("/notes/" + n["id"])["steps"][1]["manual"]
    assert patch(player, path + "/" + i, 3, checked=True)["done_count"] == 1
    assert (
        player.request("DELETE", path + "/" + i, params={"expected_version": 4})["total_count"] == 1
    )


def test_live_game_state(player, upstream):
    n = player.post("/notes/generate", 201, kind="quest", target_key=CHEF)
    path = "/notes/" + n["id"]
    assert n["unknown_count"] == n["total_count"] >= 2
    assert player.post("/notes/generate", 201, kind="milestone", target_key="Player-Owned Farm")[
        "steps"
    ]
    assert any(t["target_key"] == CHEF for t in player.get("/notes/link-targets", q="Chef"))
    assert any(t["kind"] == "place" for t in player.get("/notes/link-targets", q="Lumbridge"))
    assert not upstream.requests
    player.post(
        path + "/steps",
        201,
        expected_version=1,
        kind="skill",
        label="Cook",
        target_key="Cooking",
        target_xp=200,
    )
    for status in ("NOT_STARTED", "STARTED", "COMPLETED"):
        with player.http.app.state.services.workspace.write() as conn:
            conn.execute(
                "UPDATE accounts SET skills_json=?,quests_json=? WHERE id=?",
                (
                    json.dumps({"Cooking": {"xp": 100, "level": 2}}),
                    json.dumps(
                        {"1": {"title": CHEF, "quest_id": 1, "status": status, "eligible": True}}
                    ),
                    player.account_id,
                ),
            )
        n = player.get(path)
        skill, quest, xp = n["steps"]
        assert skill["target_level"] == 32
        assert "38 Cooking" in n["body_md"]
        assert xp["remaining_xp"] == 100
        assert xp["percent"] == 50
        if status == "NOT_STARTED":
            assert quest["status"] == "locked"
            assert "Cooking" in str(quest["reasons"])
        elif status == "STARTED":
            assert quest["status"] == "in_progress"
        else:
            assert quest["status"] == "completed"


def test_isolation(boot, tmp_path):
    server = boot(
        mode="server",
        published_host="0.0.0.0",
        principals_file=write_principals(
            tmp_path / "people.json",
            entry("admin", is_admin=True),
            entry("alice", "Alice RS"),
            entry("bob", "Bob RS"),
        ),
    )
    people = People(server)
    a, b = people.alice, people.bob
    server.get("/notes", 401)
    n = a.post("/notes", 201, title="Secret", body_md="Private")
    path = "/notes/" + n["id"]
    b.as_account(a.account_id).get("/notes", 404)
    b.get(path, 404)
    patch(b, path, 1, 404, title="No")
    b.post("/notes", 404, title="No", steps=[sub(n["id"])])
    b.post("/chat/stream", 404, message="Read", note_id=n["id"])
    assert not b.get("/notes")
    assert not b.get("/notes/link-targets", q="Secret")
    link = b.post("/notes", 201, title="Guess", body_md=f"[[note:{n['id']}|?]]")
    assert "Secret" not in str(link)
    assert not a.get(path)["backlinks"]


def test_invalid_payloads(player):
    for body in (
        {"title": "a" * 201},
        {"body_md": "😀" * 26000},
        {"steps": [TASK] * 201},
        {
            "steps": [
                {"kind": "skill", "label": "Skill", "target_key": "Cooking", "target_level": 121}
            ]
        },
    ):
        player.post("/notes", 422, **({"title": "Note"} | body))
    for invalid in ("\x00", "\ud800"):
        for body in (
            {"title": invalid},
            {"body_md": invalid},
            {"steps": [TASK | {"label": invalid}]},
            {"steps": [TASK | {"target_key": invalid}]},
        ):
            player.request(
                "POST",
                "/notes",
                422,
                content=json.dumps({"title": "A"} | body),
                headers={"content-type": "application/json"},
            )
    for body in ({"steps": ["\ud800"]}, {"target_entity": "\udfff"}):
        player.request(
            "POST",
            "/runs",
            422,
            content=json.dumps({"title": "A"} | body),
            headers={"content-type": "application/json"},
        )


def test_ai_writes(player, model):
    schema = _compact_schema(NoteDraft)
    assert "kind" in schema["$defs"]["StepDraft"]["properties"]
    create = propose(player, model, "create_note", {"title": "Cake", "steps": [TASK]})
    assert not player.get("/notes")
    applied = player.post("/proposals/apply", **create)
    nid = applied["note_id"]
    path = "/notes/" + nid
    append = propose(player, model, "add_to_note", {"note_id": nid, "body_md": "Append"})
    patch(player, path, 1, body_md="Prior")
    applied = player.post("/proposals/apply", **append)
    assert player.get(path)["body_md"] == "Prior\n\nAppend"
    undo(player, applied)
    assert player.get(path)["body_md"] == "Prior"
    rewrite = propose(
        player,
        model,
        "rewrite_note",
        {"note_id": nid, "title": "Change", "steps": [], "expected_version": 4},
    )
    patch(player, path, 4, pinned=True)
    player.post("/proposals/apply", 409, **rewrite)
    rewrite = propose(
        player, model, "rewrite_note", {"note_id": nid, "steps": [], "expected_version": 5}
    )
    applied = player.post("/proposals/apply", **rewrite)
    assert not player.get(path)["steps"]
    undo(player, applied)
    assert player.get(path)["steps"][0]["label"] == TASK["label"]
    second = propose(player, model, "create_note", {"title": "Undo this"})
    undo(player, player.post("/proposals/apply", **second))
    assert len(player.get("/notes")) == 1


@pytest.mark.parametrize("kind", ["create_note", "add_to_note", "rewrite_note"])
def test_note_preview_and_write_clean_chat_citations(player, model, kind):
    links = "[[quest:Plague's End]] and [[wiki:Prifddinas]]"
    literals = (
        "[section](https://example.org) [E1](https://example.org) `[E2]`\n\n"
        "```md\n[E3]\n```\n\n~~~\n[E4]\n~~~\n\n    [E5]\n"
    )
    body = f"## Plan [E1]\n\n- {links} [E6, E7] .\n- Super defence (3) [E1]  \n{literals}"
    clean = f"## Plan\n\n- {links}.\n- Super defence (3)  \n{literals}"
    payload = {
        "body_md": body,
        "steps": [
            {"kind": "item", "label": "10 magic logs [E6, E7]", "target_key": "Magic logs"},
            {
                "kind": "skill",
                "label": "Agility 75 (have 33) [E1]",
                "target_key": "Agility",
                "target_level": 75,
            },
            TASK | {"label": "Super defence (3) [ E1 ]"},
        ],
    }
    if kind != "create_note":
        payload["note_id"] = player.post("/notes", 201, title="Original", body_md="Old")["id"]
    if kind != "add_to_note":
        payload["title"] = "Prifddinas [E1] [E6, E7]"
    if kind == "rewrite_note":
        payload["expected_version"] = 1

    proposal = propose(player, model, kind, payload)
    preview = proposal["payload"]
    labels = ["10 magic logs", "Agility 75", "Super defence (3)"]
    assert preview["body_md"] == clean
    assert [s["label"] for s in preview["steps"]] == labels
    if kind != "add_to_note":
        assert preview["title"] == "Prifddinas"
    if kind == "create_note":
        assert proposal["summary"] == "Create note “Prifddinas”"

    applied = player.post("/proposals/apply", **proposal)
    saved = player.get("/notes/" + applied["note_id"])
    assert saved["title"] == preview.get("title", "Original")
    assert saved["body_md"] == ("Old\n\n" if kind == "add_to_note" else "") + clean
    assert [s["label"] for s in saved["steps"]] == labels


def test_nested_tasks_and_markdown_link_references_in_notes(player, model):
    links = (
        "[guide][E8], [E9][wiki], [guide [E4]](https://example.org)\n\n"
        "[E8]: https://example.org\n[wiki]: https://example.org"
    )
    body = f"- Quest [E1]\n    - Bring logs [E2][E3].\n\n{links}"
    proposal = propose(player, model, "create_note", {"title": "Plan", "body_md": body})
    assert proposal["payload"]["body_md"] == f"- Quest\n    - Bring logs.\n\n{links}"


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("Fact [E1], [E2].", "Fact."),
        ("Fact [E1], [E2] and [E3].", "Fact."),
        ("Fact [E1]; [E2] & [E3].", "Fact."),
        ("Fact ([E1]).", "Fact."),
        ("Fact ([E1], [E2]).", "Fact."),
        ("**Bring logs [E1]**", "**Bring logs**"),
        ("_Bring logs [E1] _", "_Bring logs_"),
        ("Bring [E1] **logs**", "Bring **logs**"),
        ("1. Train\n\n    - Fletch logs [E1]", "1. Train\n\n    - Fletch logs"),
        ("Example:\n\n    print('[E1]')", "Example:\n\n    print('[E1]')"),
    ],
)
def test_citation_groups_and_markdown(raw, clean):
    assert _without_citations(raw) == clean


def test_unclosed_markdown_links_do_not_rescan_the_rest_of_the_note():
    body = "[a](b " * 17065
    # Even when cleanup is needed at the very end, stay within one short pass.
    start = perf_counter()
    clean = _without_citations(body + "Fact [E1].")
    elapsed = perf_counter() - start
    assert clean == body + "Fact."
    assert elapsed < 0.05


def test_citation_only_rewrite_cannot_clear_a_body(player, model):
    nid = player.post("/notes", 201, title="Plan", body_md="Keep me")["id"]
    edit = {"note_id": nid, "expected_version": 1, "body_md": ""}
    clear = propose(player, model, "rewrite_note", edit)
    for body in ("[E1]", "([E1])"):
        payload = edit | {"body_md": body}
        model.turns.clear()
        model.calls(("propose_action", {"proposal_type": "rewrite_note", "payload": payload}))
        model.says("Please clarify.")
        assert not player.post("/ask", question="Update plan")["proposals"]
        assert "body" in model.tool_results()[0]
        player.post("/proposals/apply", 422, **(clear | {"payload": payload}))
        assert player.get("/notes/" + nid)["body_md"] == "Keep me"
    player.post("/proposals/apply", **clear)
    assert player.get("/notes/" + nid)["body_md"] == ""


def test_apply_cleans_old_proposals_and_links_items_by_name(player, model):
    proposal = propose(player, model, "create_note", {"title": "Supplies"})
    proposal["payload"].update(
        title="Supplies [E1]",
        body_md="Bring [[item:Magic logs]] [E6, E7].",
        steps=[{"kind": "item", "label": "10 magic logs [E1]", "target_key": "Magic logs"}],
    )
    path = "/notes/" + player.post("/proposals/apply", **proposal)["note_id"]
    saved = player.get(path)
    assert saved["title"] == "Supplies"
    assert saved["body_md"] == "Bring [[item:Magic logs]]."
    (step,) = saved["steps"]
    assert step["label"] == "10 magic logs"
    linked = patch(player, path + "/steps/" + step["id"], 1, add_to_wishlist=True)["steps"][0]
    (wish,) = player.get("/wishlist")
    assert linked["label"] == "10 magic logs"
    assert linked["target_key"] == wish["item_name"] == "Magic logs"
    assert linked["wishlist_item_id"] == wish["id"]
    assert linked["status"] == "in_progress"


def test_skill_labels_keep_purpose_and_drop_current_levels_only(player, model):
    labels = [
        ("Agility 75 (have 33)", "Agility 75"),
        ("Ranged 75 (currently 42)", "Ranged 75"),
        ("Fishing 75 (you have 60)", "Fishing 75"),
        ("Mining 75 (CURRENT 42)", "Mining 75"),
        ("Herblore 75 (lvl 42)", "Herblore 75"),
        ("Smithing 75 (Level 60) — Elves", "Smithing 75 — Elves"),
        ("Agility 75 — Elves", "Agility 75 — Elves"),
        ("Agility (level 75)", "Agility (level 75)"),
        ("Mining (level 75) for Elves", "Mining (level 75) for Elves"),
        ("Mining (lvl 75)", "Mining (lvl 75)"),
        ("Agility 75 (current level 33)", "Agility 75"),
        ("Agility 75 (have level 33)", "Agility 75"),
        ("Agility 75 (you have 33 Agility)", "Agility 75"),
        ("Agility 75, have 33", "Agility 75"),
    ]
    steps = [
        {"kind": "skill", "label": label, "target_key": label.split()[0], "target_level": 75}
        for label, _ in labels
    ]
    reminder = "Bring logs (have 33)"
    steps.append(TASK | {"label": reminder})
    proposal = propose(player, model, "create_note", {"title": "Skills", "steps": steps})
    assert [s["label"] for s in proposal["payload"]["steps"]] == [
        *(expected for _, expected in labels),
        reminder,
    ]


def test_citation_only_proposals_do_not_offer_or_write_empty_changes(player, model):
    nid = player.post("/notes", 201, title="Plan", steps=[TASK])["id"]
    for kind, payload, error in (
        ("create_note", {"title": "[E1]"}, "title"),
        ("rewrite_note", {"note_id": nid, "expected_version": 1, "title": "[E6, E7]"}, "title"),
        ("add_to_note", {"note_id": nid, "body_md": "[E1]"}, "append"),
        (
            "add_to_note",
            {"note_id": nid, "body_md": "[E1]", "steps": [TASK | {"label": "Bake cake [E6]"}]},
            "already",
        ),
        ("create_note", {"title": "A", "steps": [TASK | {"label": "[E1]"}]}, "label"),
    ):
        model.turns.clear()
        model.calls(("propose_action", {"proposal_type": kind, "payload": payload}))
        model.says("Please clarify.")
        assert not player.post("/ask", question="Edit my note")["proposals"]
        assert error in model.tool_results()[0]
    proposal = propose(player, model, "add_to_note", {"note_id": nid, "body_md": "More"})
    proposal["payload"]["body_md"] = "[E6, E7]"
    player.post("/proposals/apply", 422, **proposal)
    assert player.get("/notes/" + nid)["version"] == 1


def test_ai_privacy_and_withholding(player, model):
    n = player.post("/notes", 201, title="Plan", body_md="private prose 77 Mining", steps=[TASK])
    model.calls(
        ("list_notes", {}), ("search_notes", {"q": "cake"}), ("read_note", {"note_id": n["id"]})
    )
    model.says("Here's your plan.")
    result = chat(player, "What did I write?", note_id=n["id"])[-1]["message"]
    assert "private prose" in str(model.tool_results())
    assert n["id"] in str(model.requests[0]["messages"])
    assert "private prose" not in str(result["cards"])
    thread = player.get("/chat/threads")[0]
    assert "private prose" not in str(player.get("/chat/threads/" + thread["id"]))
    fact = "You need level 77 Mining."
    card = EvidenceCard(kind="note", id="E1", title=fact, facts=[fact])
    assert not ground(fact + " [E1]", [card]).text
    model.turns.clear()
    model.calls(("propose_action", {"proposal_type": "create_note", "payload": {"title": "Draft"}}))
    model.says(fact)
    model.says(fact)
    result = chat(player, "Make a note")[-1]["message"]
    assert result["error"] == FULLY_WITHHELD, result
    assert result["proposals"]


def test_prerequisites_tracking_and_next(player):
    services = player.http.app.state.services
    with services.knowledge.write() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO quest_prerequisites VALUES(?, 'quest', ?, '', 0)",
            (CHEF, "First quest"),
        )
    progress = {
        str(i): {"title": title, "quest_id": i, "status": "NOT_STARTED", "eligible": True}
        for i, title in enumerate([CHEF, "First quest"], 1)
    }
    with services.workspace.write() as conn:
        conn.execute(
            "UPDATE accounts SET quests_json=? WHERE id=?",
            (json.dumps(progress), player.account_id),
        )
    seed = player.post("/notes/generate", 201, kind="quest", target_key=CHEF)
    assert seed["steps"][0]["target_key"] == "First quest"
    plan = player.post(
        "/notes",
        201,
        title="Test",
        steps=[{"kind": "quest", "target_key": CHEF, "label": CHEF}, TASK],
    )
    assert plan["do_next"]["label"] == TASK["label"]
    assert "First quest" in str(plan["steps"][0]["reasons"])
    run = player.post("/quests/launch", 201, quest=CHEF)
    player.put(
        "/runs/" + run["id"] + "/steps/" + run["steps"][0]["id"],
        checked=True,
        expected_version=run["version"],
    )
    tracked = player.get("/notes/" + plan["id"])["steps"][0]
    assert tracked["guide_done"] == 1
    assert tracked["status"] == "in_progress"


def test_ai_cannot_read_or_edit_other_character(player, model):
    other = player.add_account("Other")
    nid = other.post("/notes", 201, title="Secret", body_md="private prose")["id"]
    model.calls(
        ("read_note", {"note_id": nid}),
        ("search_notes", {"q": "Secret"}),
        (
            "propose_action",
            {"proposal_type": "add_to_note", "payload": {"note_id": nid, "body_md": "x"}},
        ),
    )
    model.says("I couldn't find it.")
    result = chat(player, "Read and append")[-1]["message"]
    assert "private prose" not in str(model.tool_results())
    assert "Secret" not in str(model.tool_results())
    assert not result["proposals"]
    assert "Unknown note" in str(model.tool_results())


def test_skill_completion_and_corrupt_cycle_guard(player):
    with player.http.app.state.services.workspace.write() as conn:
        conn.execute(
            "UPDATE accounts SET skills_json=? WHERE id=?",
            (json.dumps({"Mining": {"level": 10, "xp": 1200}}), player.account_id),
        )
    skill = {"kind": "skill", "label": "Mine", "target_key": "Mining"}
    n = player.post(
        "/notes",
        201,
        title="Mine",
        steps=[skill | {"target_level": 10}, skill | {"target_xp": 1200}],
    )
    assert n["done_count"] == 2
    with player.http.app.state.services.workspace.write() as conn:
        conn.execute(
            "UPDATE note_steps SET kind='note',target_key=note_id WHERE note_id=?", (n["id"],)
        )
    assert player.get("/notes/" + n["id"])["unknown_count"] == 2


def test_limits_apply_across_multiple_writes(player):
    n = player.post("/notes", 201, title="Full", steps=[TASK] * 200)
    path = "/notes/" + n["id"]
    player.post(path + "/steps", 422, expected_version=1, **TASK)
    assert player.get(path)["version"] == 1
    with player.http.app.state.services.workspace.write() as conn:
        conn.executemany(
            "INSERT INTO notes(id,account_id,title,created_at,updated_at)"
            " VALUES(?,?,'test','t','t')",
            ((str(i), player.account_id) for i in range(499)),
        )
    player.post("/notes", 422, title="One too many")
    player.add_account("Other").post("/notes", 201, title="Still allowed")


def test_backlinks_follow_body_replacement(player):
    target = player.post("/notes", 201, title="First")
    body = f"[[note:{target['id']}|First]]"
    src = player.post("/notes", 201, title="Second", body_md=body + body)
    assert player.get("/notes/" + target["id"])["backlink_count"] == 1
    patch(player, "/notes/" + src["id"], 1, body_md="Revised")
    assert not player.get("/notes/" + target["id"])["backlinks"]


def test_unknown_quest_does_not_create_a_plan(player):
    player.post("/notes/generate", 404, kind="quest", target_key="Imaginary quest")
    assert not player.get("/notes")


def test_invalid_proposal_ids(player, model):
    create = propose(player, model, "create_note", {"title": "A"})
    for endpoint, body in (
        ("apply", create | {"id": "\ud800"}),
        ("undo", {"proposal_id": "\udfff", "post_apply_version": 1}),
    ):
        player.request(
            "POST",
            "/proposals/" + endpoint,
            422,
            content=json.dumps(body),
            headers={"content-type": "application/json"},
        )
    assert not player.get("/notes")


def test_ground_only_typed_plan_progress_and_targets(player, model):
    reward = "Plague's End gives 999,999 Herblore XP"
    price = "Prayer potion costs 5 gp"
    skill = {"kind": "skill", "label": "Cook", "target_key": "Cooking", "target_level": 32}
    n = player.post(
        "/notes",
        201,
        title="Next, train Prayer to level 32",
        body_md=reward,
        steps=[skill, TASK | {"label": price}, skill | {"target_level": 45}],
    )
    good = [
        "You have 0 of 3 steps done",
        "You have completed 0 of 3 steps",
        "Cooking target level 32",
        "Train Cooking to level 32",
        "Next, train Cooking to level 32",
    ]
    bad = [
        "Next, train Prayer to level 32",
        "Next, train Cooking to level 45",
        "Next, train Cooking to level 32 for 5 gp",
        "You have completed 1 of 3 steps",
        "You have completed 0 of 2 steps",
        price,
        reward,
        "Prayer target level 32",
        "Cooking target level 33",
        "You have 1 of 2 steps done",
        "Plague's End requires level 32 Cooking",
        "Cooking target level 32 gives 5 gp",
    ]
    for lines, allowed in [(good, True), (bad, False)]:
        model.turns.clear()
        model.calls(("read_note", {"note_id": n["id"]}))
        reply = "\n".join(line + " [E1]" for line in lines)
        model.says(reply)
        model.says(reply)
        response = player.post("/ask", question="How is my plan going?")
        if allowed:
            assert response["text"] == reply
        else:
            assert response["error"] == FULLY_WITHHELD, response


def test_truncated_body_is_safe_at_proposal_and_apply(player, model):
    content = "🍰" * 2048 + "!"
    nid = player.post("/notes", 201, title="Long", body_md=content)["id"]
    change = {"note_id": nid, "expected_version": 1, "body_md": "Oops"}
    model.calls(("propose_action", {"proposal_type": "rewrite_note", "payload": change}))
    model.says("Please edit directly.")
    assert not player.post("/ask", question="Rewrite")["proposals"]
    assert "add_to_note" in str(model.tool_results())
    rename = propose(
        player, model, "rewrite_note", {"note_id": nid, "expected_version": 1, "title": "New"}
    )
    player.post("/proposals/apply", 422, **(rename | {"payload": change}))
    player.post("/proposals/apply", **rename)
    assert player.get("/notes/" + nid)["body_md"] == content


def test_deleted_subnote_undo_and_permanent_snapshot_removal(player, model):
    child = player.post("/notes", 201, title="Child")["id"]
    parent = player.post(
        "/notes", 201, title="Plan", body_md="Secret snapshot", steps=[sub(child), TASK]
    )["id"]
    rewrite = propose(
        player,
        model,
        "rewrite_note",
        {
            "note_id": parent,
            "steps": [],
            "body_md": "Replace",
            "expected_version": 1,
        },
    )
    applied = player.post("/proposals/apply", **rewrite)
    player.request("DELETE", "/notes/" + child, 204, params={"expected_version": 1})
    undo(player, applied)
    note = player.get("/notes/" + parent)
    assert [step["kind"] for step in note["steps"]] == ["text"]
    assert note["body_md"] == "Secret snapshot"
    append = propose(player, model, "add_to_note", {"note_id": parent, "body_md": "More"})
    player.post("/proposals/apply", **append)
    player.request("DELETE", "/notes/" + parent, 204, params={"expected_version": 4})
    with player.http.app.state.services.workspace.read() as conn:
        rows = conn.execute("SELECT result_json FROM proposal_executions").fetchall()
        assert rows
        assert all("Secret snapshot" not in row[0] for row in rows)
    assert player.post("/proposals/apply", **append)["replayed"]
    assert not player.get("/notes")


def test_plan_xp_target_cannot_verify_quest_rewards(player, model):
    skill = {"kind": "skill", "label": "Train", "target_key": "Herblore", "target_xp": 999999}
    nid = player.post("/notes", 201, title="Train", steps=[skill])["id"]
    model.calls(("read_note", {"note_id": nid}))
    allowed = "Herblore target 999,999 XP [E1]"
    model.says(allowed + "\nPlague's End gives 999,999 Herblore XP [E1]")
    model.says(allowed)
    result = player.post("/ask", question="What target did I set?")
    assert result["text"] == allowed + "\n\n" + PARTLY_WITHHELD


def test_append_skips_duplicates_in_preview_and_after_concurrent_edit(player, model):
    quest = {"kind": "quest", "target_key": "Making History", "label": "History"}
    skill = {"kind": "skill", "target_key": "Agility", "target_level": 75, "label": "Train"}
    item = {"kind": "item", "target_key": "Bucket of milk", "label": "Milk"}
    nid = player.post("/notes", 201, title="Plan", steps=[quest, skill, TASK])["id"]
    path = f"/notes/{nid}"
    append = propose(
        player,
        model,
        "add_to_note",
        {
            "note_id": nid,
            "steps": [
                quest | {"target_key": "MAKING HISTORY (quest)", "label": "Again"},
                skill | {"target_key": "agility"},
                {"kind": "text", "label": "  BAKE    CAKE "},
                item,
                item | {"target_key": "bucket of milk", "label": "Again"},
                skill | {"target_level": 80},
                skill | {"target_level": None, "target_xp": 75},
            ],
        },
    )
    assert [s["label"] for s in append["payload"]["steps"]] == ["Milk", "Train", "Train"]
    player.post(path + "/steps", 201, expected_version=1, **item)
    applied = player.post("/proposals/apply", **append)
    steps = player.get(path)["steps"]
    assert [s["kind"] for s in steps] == ["quest", "skill", "text", "item", "skill", "skill"]
    assert steps[-2]["target_level"] == 80
    assert steps[-1]["target_xp"] == 75
    undo(player, applied)
    assert player.get(path)["steps"] == steps[:4]


def test_duplicate_only_append_has_no_button_or_write(player, model):
    nid = player.post("/notes", 201, title="Plan")["id"]
    payload = {"note_id": nid, "steps": [TASK]}
    pending = propose(player, model, "add_to_note", payload)
    path = f"/notes/{nid}"
    player.post(path + "/steps", 201, expected_version=1, **TASK)
    error = player.post("/proposals/apply", 422, **pending)
    assert "Those steps are already in the note" in str(error)
    assert player.get(path)["version"] == 2
    model.turns.clear()
    model.calls(("propose_action", {"proposal_type": "add_to_note", "payload": payload}))
    model.says("Already there.")
    assert not player.post("/ask", question="Add this task")["proposals"]
    assert model.tool_results() == ["ERROR: Those steps are already in the note"]
    body = propose(player, model, "add_to_note", payload | {"body_md": "Useful"})
    assert body["payload"]["steps"] == []
    player.post("/proposals/apply", **body)
    note = player.get(path)
    assert note["body_md"] == "Useful"
    assert note["total_count"] == 1


def test_append_checks_step_limit_after_dedupe_and_again_on_apply(player, model):
    steps = [{"kind": "text", "label": f"Task {n}"} for n in range(199)]
    nid = player.post("/notes", 201, title="Plan", steps=steps)["id"]
    payload = {"note_id": nid, "steps": [steps[0], TASK, TASK]}
    pending = propose(player, model, "add_to_note", payload)
    assert len(pending["payload"]["steps"]) == 1
    path = f"/notes/{nid}"
    player.post(path + "/steps", 201, expected_version=1, kind="text", label="Something else")
    error = player.post("/proposals/apply", 422, **pending)
    assert "at most 200 steps" in str(error)
    assert player.get(path)["version"] == 2
    model.turns.clear()
    model.calls(("propose_action", {"proposal_type": "add_to_note", "payload": payload}))
    model.says("This plan is full.")
    assert not player.post("/ask", question="Add this task")["proposals"]
    assert "at most 200 steps" in model.tool_results()[0]


def test_rewrite_keeps_first_step_per_kind_and_target(player, model):
    linked = player.post("/notes", 201, title="Other")["id"]
    nid = player.post("/notes", 201, title="Plan", steps=[TASK, TASK])["id"]
    steps = [
        TASK,
        sub(linked),
        *(
            {"kind": kind, "label": kind, "target_key": "Lumbridge"}
            for kind in ("item", "wiki", "place")
        ),
    ]
    duplicates = [dict(s, label="duplicate", target_key=s["target_key"].upper()) for s in steps[1:]]
    proposal = propose(
        player,
        model,
        "rewrite_note",
        {
            "note_id": nid,
            "expected_version": 1,
            "steps": [
                *steps,
                {"kind": "text", "label": "BAKE \t cake", "checked": True},
                *duplicates,
            ],
        },
    )
    assert [s["label"] for s in proposal["payload"]["steps"]] == [s["label"] for s in steps]
    assert proposal["payload"]["steps"][0]["checked"]
    player.post("/proposals/apply", **proposal)
    saved = player.get(f"/notes/{nid}")["steps"]
    assert saved[0]["checked"]
    assert [s["kind"] for s in saved] == ["text", "note", "item", "wiki", "place"]
