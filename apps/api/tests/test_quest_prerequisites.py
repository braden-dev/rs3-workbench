"""Module:Questreq/data from a single Wiki read through the player-facing views."""

import sqlite3

import pytest

from rs3_workbench.adapters.quest_prerequisites import MODULE, parse_prerequisites
from rs3_workbench.db.connection import Database
from rs3_workbench.db.knowledge import replace_bucket
from rs3_workbench.db.quest_prerequisites import Prerequisites, save_prerequisites
from rs3_workbench.llm.grounding import ground
from rs3_workbench.llm.tool_registry import EvidenceCard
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


def test_chain_orders_shared_partial_dependencies_once_and_breaks_cycles(knowledge: Database):
    with knowledge.write() as conn:
        save_prerequisites(
            conn,
            parse_prerequisites(
                """return {["A"]={"B","D","Misc:Visit town"}, ["B"]={"Partial:C"},
                ["C"]={"a (quest)"}, ["D"]={"c","B"}}"""
            ),
        )
        graph = Prerequisites(conn)
        assert graph.chain("A") == ["C", "B", "D"]
        # C is still needed through D even when the B branch is complete.
        assert graph.chain("A", skip={"b"}) == ["c", "D"]
        assert [r.target for r in graph.direct("A")] == ["B", "D", ""]
        assert not graph.chain("Unknown")


def _save_requirements(conn: sqlite3.Connection, page: str, levels: dict[str, int]) -> None:
    from rs3_workbench.adapters.wiki_pages import QuestRequirements, QuickGuide, SkillNeed
    from rs3_workbench.core.steps import StepDraft
    from rs3_workbench.db.guides import save_guide
    from tests.fakes import START

    guide = QuickGuide(
        quest_page=page,
        guide_title=page,
        content_hash=page,
        requirements=QuestRequirements(
            skills=[SkillNeed(skill=skill, level=level) for skill, level in levels.items()]
        ),
        sections=[],
        steps=[StepDraft(title="Start")],
    )
    save_guide(conn, guide, origin="test", fetched_at=START)


def test_quest_points_stay_in_plan_text_for_target_and_prerequisite(player: Client) -> None:
    with player.http.app.state.services.knowledge.write() as conn:
        save_prerequisites(conn, parse_prerequisites('return {["Finale"]={"Bridge"}}'))
        _save_requirements(conn, "Bridge", {"Quest points": 107, "Mining": 45})
        _save_requirements(conn, "Finale", {"Mining": 50})
    for target, level in (("Bridge", 45), ("Finale", 50)):
        plan = player.post("/notes/generate", 201, kind="quest", target_key=target)
        assert plan["body_md"] == "- 107 Quest points"
        assert [
            (s["target_key"], s["target_level"]) for s in plan["steps"] if s["kind"] == "skill"
        ] == [("Mining", level)]


def test_completed_branch_prunes_unknown_ancestors_in_plan_and_card(
    player: Client, model: ScriptedModel, upstream: FakeUpstream
) -> None:
    progress = {"Finale": "NOT_STARTED", "Bridge": "COMPLETED"}
    serve_players(upstream, {"Iron A": player_payload({}, progress)})
    player.post(f"/accounts/{player.account_id}/sync")
    with player.http.app.state.services.knowledge.write() as conn:
        save_prerequisites(
            conn,
            parse_prerequisites(
                'return {["Finale"]={"Bridge"}, ["Bridge"]={"Anachronia base camp tutorial"}}'
            ),
        )
    plan = player.post("/notes/generate", 201, kind="quest", target_key="Finale")
    assert [s["target_key"] for s in plan["steps"]] == ["Finale"]
    facts = quest(player, model, "Finale")["facts"]
    assert "Requirement (met): Bridge" in facts
    assert "Anachronia base camp tutorial" not in str(facts)


@pytest.mark.parametrize("with_guide", [True, False])
def test_card_and_plan_share_remaining_chain_and_highest_skills(
    player: Client, model: ScriptedModel, upstream: FakeUpstream, with_guide: bool
):
    progress = {
        "Finale": "NOT_STARTED",
        "Bridge": "STARTED",
        "Beginning": "NOT_STARTED",
        "Finished": "COMPLETED",
    }
    payload = player_payload({"Mining": 25, "Agility": 50, "Fishing": 90}, progress)
    payload["quests"]["3"]["eligible"] = True
    serve_players(upstream, {"Iron A": payload})
    player.post(f"/accounts/{player.account_id}/sync")
    upstream.requests.clear()
    with player.http.app.state.services.knowledge.write() as conn:
        save_prerequisites(
            conn,
            parse_prerequisites(
                """return {["Finale"]={"Bridge"}, ["Bridge"]={"Beginning","Finished"}}"""
            ),
        )
        guides = {
            "Bridge": {"Agility": 56, "Mining": 55, "Fishing": 65},
            "Beginning": {"Mining": 12},
            "Finished": {"Cooking": 95, "Mining": 90},
        }
        if with_guide:
            guides["Finale"] = {"Agility": 75}
        for page, levels in guides.items():
            _save_requirements(conn, page, levels)
    facts = quest(player, model, "Finale")["facts"]
    assert "Remaining prerequisite quest chain: Beginning (ready) → Bridge (in progress)" in facts
    assert (
        "Prerequisite skill (unmet) for Bridge: 55 Mining (this character has 25 Mining)" in facts
    )
    assert not any("Fishing" in fact or "Cooking" in fact for fact in facts)
    assert ("56 Agility" in str(facts)) is not with_guide
    assert ("75 Agility" in str(facts)) is with_guide
    plan = player.post("/notes/generate", 201, kind="quest", target_key="Finale")
    assert [s["target_key"] for s in plan["steps"] if s["kind"] == "quest"] == [
        "Beginning",
        "Bridge",
        "Finale",
    ]
    assert sorted(
        (s["target_key"], s["target_level"]) for s in plan["steps"] if s["kind"] == "skill"
    ) == [("Agility", 75 if with_guide else 56), ("Fishing", 65), ("Mining", 55)]
    assert plan["steps"][-1]["target_key"] == "Finale"
    assert not upstream.requests

    progress["Finale"] = "COMPLETED"
    serve_players(upstream, {"Iron A": player_payload({}, progress)})
    player.post(f"/accounts/{player.account_id}/sync")
    facts = quest(player, model, "Finale")["facts"]
    assert not any("Remaining prerequisite" in f or "Prerequisite skill" in f for f in facts)


def test_prerequisite_card_alone_grounds_current_and_required_levels(
    player: Client, model: ScriptedModel, upstream: FakeUpstream
) -> None:
    with player.http.app.state.services.knowledge.write() as conn:
        save_prerequisites(
            conn, parse_prerequisites("""return {["Plague's End"]={"Within the Light"}}""")
        )
        _save_requirements(conn, "Within the Light", {"Fletching": 70})
    unknown = quest(player, model, "Plague's End")
    assert "Prerequisite skill (unknown) for Within the Light: 70 Fletching" in unknown["facts"]

    progress = {"Plague's End": "NOT_STARTED", "Within the Light": "NOT_STARTED"}
    serve_players(upstream, {"Iron A": player_payload({"Fletching": 52}, progress)})
    player.post(f"/accounts/{player.account_id}/sync")
    card = EvidenceCard.model_validate(quest(player, model, "Plague's End"))
    assert (
        "Prerequisite skill (unmet) for Within the Light: 70 Fletching "
        "(this character has 52 Fletching)" in card.facts
    )
    text = "You need 70 Fletching (you have 52) for Within the Light [E1]."
    assert ground(text, [card]).text == text
    for unsupported in (
        text.replace("52", "51"),
        "You need 52 Fletching (you have 70) [E1].",
        "You need 52 Fletching for Within the Light [E1].",
        "You have 70 Fletching [E1].",
    ):
        result = ground(unsupported, [card])
        assert not result.text, unsupported
        assert result.sentences_withheld == 1


@pytest.mark.parametrize(
    ("fact", "supported", "unsupported"),
    [
        ("Skills: Mining 20, Agility 33", "You're at 33 Agility", "You need 33 Agility"),
        ("Your Agility is 33", "You have 33 Agility", "33 Agility is required"),
        ("Needs 75 Agility (have 33)", "75 Agility", "Your Agility is 75"),
        ("It requires 75 Agility", "75 Agility required", "You’re at 75 Agility"),
        ("Requirement (unmet): 75 Agility", "You need 75 Agility", "You have 75 Agility"),
        ("Requirement (unmet): 75 Agility", "Skills: 75 Agility", "You're at 75 Agility"),
        ("Skills: Mining 20, Agility 33", "Your Agility is 33", "It requires 33 Agility"),
        ("Requires 75 Agility and 70 Mining", "You need 70 Mining", "You have 70 Mining"),
        (
            "Prerequisite skill (unmet) for Within the Light: 70 Fletching"
            " (this character has 52 Fletching)",
            "You must have 70 Fletching",
            "You must have 52 Fletching",
        ),
        (
            "Prerequisite skill (unmet) for Within the Light: 70 Fletching"
            " (this character has 52 Fletching)",
            "You should have 70 Fletching",
            "You should have 52 Fletching",
        ),
        (
            "Prerequisite skill (unmet) for Within the Light: 70 Fletching"
            " (this character has 52 Fletching)",
            "You'll have to have 70 Fletching",
            "You'll have to have 52 Fletching",
        ),
        (
            "Requirement (unmet): 75 Agility (this character has 33 Agility)",
            "Make sure you have 75 Agility before starting",
            "Make sure you have 33 Agility before starting",
        ),
        (
            "Requirement (unmet): 75 Agility (this character has 33 Agility)",
            "You can start once you have 75 Agility",
            "You can start once you have 33 Agility",
        ),
    ],
)
def test_explicit_level_roles_must_agree(fact: str, supported: str, unsupported: str):
    card = EvidenceCard(id="E1", kind="quest", title="Quest", facts=[fact])
    assert ground(supported + " [E1].", [card]).text == supported + " [E1]."
    assert not ground(unsupported + " [E1].", [card]).text


def test_plan_keeps_unknown_quests_once_and_reserves_the_goal_at_the_step_limit(player: Client):
    from rs3_workbench.adapters.quest_prerequisites import Prerequisite

    title = "Chef's Assistant"
    with player.http.app.state.services.knowledge.write() as conn:
        save_prerequisites(
            conn,
            parse_prerequisites(
                """return {["Chef's Assistant"]={"B","B"}, ["B"]={"Partial:C"},
                ["C"]={"Chef's Assistant"}}"""
            ),
        )
    plan = player.post("/notes/generate", 201, kind="quest", target_key=title)
    assert [s["target_key"] for s in plan["steps"] if s["kind"] == "quest"] == ["C", "B", title]
    assert "Partial completion of C" in plan["body_md"]
    with player.http.app.state.services.knowledge.write() as conn:
        save_prerequisites(
            conn,
            [
                Prerequisite(title if i == 0 else f"Quest {i}", "quest", f"Quest {i + 1}", "", 0)
                for i in range(1100)
            ],
        )
    plan = player.post("/notes/generate", 201, kind="quest", target_key=title)
    assert plan["total_count"] == 200
    assert plan["steps"][0]["target_key"] == "Quest 1100"
    assert plan["steps"][-1]["target_key"] == title
    assert any(s["kind"] == "skill" for s in plan["steps"])
    assert "did not fit" in plan["body_md"]
