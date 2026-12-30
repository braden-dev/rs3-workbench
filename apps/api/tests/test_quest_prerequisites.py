"""Module:Questreq/data from a single Wiki read through the player-facing views."""

import pytest

from rs3_workbench.adapters.quest_prerequisites import MODULE, parse_prerequisites
from rs3_workbench.db.connection import Database
from rs3_workbench.db.knowledge import replace_bucket
from rs3_workbench.db.quest_prerequisites import Prerequisites, save_prerequisites
from rs3_workbench.sync.incremental import WikiSync
from tests.fakes import Client, FakeUpstream, FakeWiki, ScriptedModel, player_payload, serve_players
from tests.test_research import quest, research

DATA = r"""
-- Part of [[Template:Questreq]]'s implementation
local quests = {
    ["Biohazard"] = {"Plague City"},
    ["Plague City"] = {},
    ["Follows:Biohazard"] = {"Optional"},
    ["Full:Biohazard"] = {"Optional"},
    ["Suggests:Biohazard"] = {"Optional"},
    ["Plague's End"] = {"Within the Light", "Catapult Construction", "Making History"},
    ["Another"] = {
        "Partial:Desert Treasure", "Misc:Ability to enter [[Morytania]]",
        "Full:Missing My Mummy", "Follows:Optional", "Suggests:Optional",
        "Recipe for Disaster: Freeing King Awowogei", -- real title
        'Misc:Visit [[Leela#Tomb|Senliten\'s tomb]]',
    },
}

return quests
"""


def test_only_hard_prerequisites_in_original_order() -> None:
    assert parse_prerequisites(DATA) == [
        ("Biohazard", "quest", "Plague City", "Plague City", 0),
        ("Plague's End", "quest", "Within the Light", "Within the Light", 0),
        ("Plague's End", "quest", "Catapult Construction", "Catapult Construction", 1),
        ("Plague's End", "quest", "Making History", "Making History", 2),
        ("Another", "partial_quest", "Desert Treasure", "Partial:Desert Treasure", 0),
        ("Another", "misc", "", "Ability to enter Morytania", 1),
        (
            "Another",
            "quest",
            "Recipe for Disaster: Freeing King Awowogei",
            "Recipe for Disaster: Freeing King Awowogei",
            5,
        ),
        ("Another", "misc", "", "Visit Senliten's tomb", 6),
    ]


@pytest.mark.parametrize(
    "broken",
    [
        DATA[:-8],
        DATA + " doSomething()",
        DATA.replace('"Plague City"', 'os.getenv("name")'),
        DATA.replace("Plague's End", "BIOHAZARD"),
        'return {["Quest"] = {}}',
        'return {["Quest"] = {"Partial:"}}',
    ],
)
def test_broken_or_executable_input_is_rejected(broken: str) -> None:
    with pytest.raises(ValueError, match="prerequisite"):
        parse_prerequisites(broken)


async def test_full_then_incremental_and_failed_refresh(
    knowledge: Database, sync: WikiSync, wiki: FakeWiki
) -> None:
    wiki.pages[MODULE] = (1, DATA)
    wiki.buckets["infobox_quest"] = [{"name": "Biohazard", "page_name": "Biohazard", "id": 1}]
    assert MODULE in (await sync.sync_buckets(["infobox_quest"])).pages_refreshed
    with knowledge.read() as conn:
        assert Prerequisites(conn).direct("Biohazard")[0].target == "Plague City"
    wiki.pages[MODULE] = (2, DATA.replace("Plague City", "New Quest"))
    assert MODULE in (await sync.run_incremental()).pages_refreshed
    assert len([q for q in wiki.queries if q.get("titles") == MODULE]) == 2
    for source in ("return nonsense", 'return {["Other"] = {"Lost"}}', None):
        if source:
            wiki.pages[MODULE] = (3, source)
        else:
            del wiki.pages[MODULE]
        assert (await sync.run_incremental()).status == "ok"
        with knowledge.read() as conn:
            assert Prerequisites(conn).direct("Biohazard")[0].target == "New Quest"


def test_disambiguation_cycles_and_old_database(knowledge: Database) -> None:
    with knowledge.write() as conn:
        replace_bucket(
            conn,
            "infobox_quest",
            [
                {"name": "Tears of Guthix", "page_name": "Tears of Guthix (quest)", "id": 1},
                {"name": "Another", "page_name": "Another (story)", "id": 2},
            ],
        )
        save_prerequisites(
            conn,
            parse_prerequisites(
                'return {["Tears of Guthix"]={"Another"}, ["Another (story)"]={"Tears of Guthix"}}'
            ),
        )
        graph = Prerequisites(conn)
        assert graph.direct("tears of guthix (quest)")[0].target == "Another (story)"
        assert graph.direct("Another")[0].target == "Tears of Guthix (quest)"
        conn.execute("DROP TABLE quest_prerequisites")
        assert not Prerequisites(conn).direct("Another")


def test_each_view_names_the_same_blocker(
    player: Client, model: ScriptedModel, upstream: FakeUpstream
) -> None:
    payload = player_payload(
        {"Mining": 60},
        dict.fromkeys(
            [
                "Biohazard",
                "Plague City",
                "Plague's End",
                "Within the Light",
                "Catapult Construction",
                "Making History",
                "Extra",
            ],
            "NOT_STARTED",
        ),
    )
    serve_players(upstream, {"Iron A": payload})
    player.post(f"/accounts/{player.account_id}/sync")
    with player.http.app.state.services.knowledge.write() as conn:
        save_prerequisites(
            conn, parse_prerequisites(DATA.replace('"Making History"', '"Making History", "Extra"'))
        )
        conn.execute(
            "INSERT INTO quest_xp_rewards(page_name,quest_key,quest_name,skill,xp,is_lamp) "
            "VALUES ('Biohazard','biohazard','Biohazard','Attack',100,0)"
        )
    quests = {q["page"]: q for q in player.get("/quests")}
    assert quests["Biohazard"]["locked_reasons"] == ["Needs Plague City"]
    reasons = quests["Plague's End"]["locked_reasons"]
    assert "Needs Within the Light, Catapult Construction, Making History + 1 more quest" in reasons
    assert "Needs 75 Mining (have 60)" in reasons
    step = {"kind": "quest", "target_key": "Plague's End", "label": "Unlock Prifddinas"}
    plan = player.post("/notes", 201, title="Prifddinas", steps=[step])
    assert plan["steps"][0]["reasons"][-4:] == [
        "Needs Within the Light",
        "Needs Catapult Construction",
        "Needs Making History",
        "Needs Extra",
    ]
    rewards = player.get("/skilling/Attack")["quest_xp"]["close_to_unlock"]
    assert next(q for q in rewards if q["quest"] == "Biohazard")["missing_requirements"] == [
        "Needs Plague City"
    ]
    unlocks = player.get("/skilling/Mining")["key_unlocks"]
    assert any("Within the Light" in line for u in unlocks for line in u["missing"])
    facts = quest(player, model, "Biohazard")["facts"]
    assert "In the way: Needs Plague City" in facts
    assert not any("missing skill or quest" in line for line in facts)
    message, _ = research(
        player, model, "Hm?", [("get_quest_xp_rewards", {"skill": "Attack"})], says="See below."
    )
    assert any("Needs Plague City" in line for line in message["cards"][0]["facts"])


def test_run_rechecks_progress_and_retains_unexplained_jagex_lock(
    player: Client, upstream: FakeUpstream
) -> None:
    title = "Chef's Assistant"
    run = player.post("/quests/launch", 201, quest=title)
    path = f"/quests/runs/{run['id']}/prep"
    with player.http.app.state.services.knowledge.write() as conn:
        save_prerequisites(
            conn,
            parse_prerequisites(
                """return {["Chef's Assistant"] = {"Plague City", "Partial:Desert Treasure",
                "Misc:Ability to enter [[Morytania]]"}}"""
            ),
        )
    assert [c["status"] for c in player.get(path)["requirements"][:3]] == ["unknown"] * 3
    for progress, status in [("NOT_STARTED", "unmet"), ("STARTED", "unmet"), ("COMPLETED", "met")]:
        payload = player_payload(
            {"Cooking": 99},
            {
                title: "NOT_STARTED",
                "Plague City": progress,
                "Desert Treasure": progress,
            },
        )
        serve_players(upstream, {"Iron A": payload})
        player.post(f"/accounts/{player.account_id}/sync")
        checks = player.get(path)["requirements"]
        first, partial, misc = checks[:3]
        assert first["quest"] == "Plague City"
        assert first["status"] == status
        assert first["label"] == "Plague City" + (" (in progress)" if progress == "STARTED" else "")
        assert partial["label"] == "Partial completion of Desert Treasure"
        assert partial["status"] == ("met" if progress == "COMPLETED" else "unknown")
        assert misc["label"] == "Ability to enter Morytania"
        assert misc["status"] == "unknown"
        assert any("not yet eligible" in c["label"] for c in checks) == (progress == "COMPLETED")
