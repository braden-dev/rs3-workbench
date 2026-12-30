"""Skill planning through the real API, with isolated local catalogues."""

import json
from collections.abc import Callable

import pytest

from rs3_workbench.core.skills import SKILLS
from rs3_workbench.db.knowledge import quest_key
from tests.fakes import Client, FakeUpstream, player_payload, serve_players


@pytest.fixture
def fresh(boot: Callable[..., Client]) -> Client:
    return boot()


def test_before_either_sync(fresh: Client) -> None:
    player = fresh.add_account("Free", is_members=False)
    overview = player.get("/skilling/overview")
    assert not overview["is_synced"]
    assert overview["total_level"] == 0
    assert not overview["lowest_skills"]
    assert [s["skill"] for s in overview["skills"]] == list(SKILLS)
    assert all(s["level"] is None and not s["is_lowest"] for s in overview["skills"])
    assert [s["skill"] for s in overview["skills"] if s["is_elite"]] == ["Invention"]
    assert overview["skills"][0]["primary_guide"]["page"] == "Free-to-play melee training"
    for skill in SKILLS:
        detail = player.get(f"/skilling/{skill.lower()}")
        assert detail["guides"][-1]["page"] == skill
        assert detail["quest_xp"]["is_missing"]
        assert not any(detail["methods"].values())
        assert detail["key_unlocks"]
        for unlock in detail["key_unlocks"]:
            assert bool(unlock["missing"]) == (unlock["status"] != "unlocked")
    player.get("/skilling/NotASkill", 404)
    fresh.get("/skilling/overview", 404)


@pytest.mark.parametrize(
    "mode", ["ironman", "hardcore_ironman", "group_ironman", "competitive_gim"]
)
def test_guides_keep_alternatives(fresh: Client, mode: str) -> None:
    player = fresh.add_account("Test", mode, is_members=False)
    standard = {
        "Agility": "Agility training",
        "Hunter": "Hunter training",
        "Constitution": "Free-to-play Constitution training",
        "Dungeoneering": "Free-to-play Dungeoneering training",
    }
    for row in player.get("/skilling/overview")["skills"]:
        skill, guide = row["skill"], row["primary_guide"]
        if skill in standard:
            assert guide["page"] == standard[skill]
        else:
            topic = "Melee" if skill in {"Attack", "Defence", "Strength"} else skill
            assert guide["label"] == "Ironman"
            assert guide["page"] == f"Ironman Mode/Guide/{topic}"
    assert [g["page"] for g in player.get("/skilling/Mining")["guides"]] == [
        "Ironman Mode/Guide/Mining",
        "Free-to-play Mining training",
        "Pay-to-play Mining training",
        "Mining",
    ]
    assert player.get("/skilling/Defence")["guides"][1]["page"] == "Defence training"
    assert player.get("/skilling/Necromancy")["guides"][1]["page"] == "Necromancy training"


def test_ironman_training_links_are_skill_specific(fresh: Client) -> None:
    player = fresh.add_account("Test", "ironman")
    for skill in ("Hunter", "Agility", "Constitution", "Dungeoneering"):
        guides = player.get(f"/skilling/{skill}")["guides"]
        prefix = "Pay-to-play " if skill in {"Constitution", "Dungeoneering"} else ""
        assert guides[0]["page"] == f"{prefix}{skill} training"
        assert guides[0]["label"] == "P2P"
        assert all("Ironman" not in g["label"] and "Ironman" not in g["page"] for g in guides)
    for skill in ("Herblore", "Mining"):
        guide = player.get(f"/skilling/{skill}")["guides"][0]
        assert guide["label"] == "Ironman"
        assert guide["page"] == f"Ironman Mode/Guide/{skill}"


def test_quest_xp_and_cross_skill_milestones(fresh: Client, upstream: FakeUpstream) -> None:
    player = fresh.add_account("Amy")
    payload = player_payload(
        {"Farming": 17, "Construction": 17, "Mining": 70},
        {
            "First": "STARTED",
            "Second": "NOT_STARTED",
            "Third": "COMPLETED",
            "Fourth": "NOT_STARTED",
            "Fifth": "NOT_STARTED",
            "A Fairy Tale I - Growing Pains": "COMPLETED",
        },
    )
    payload["quests"]["2"]["eligible"] = True
    serve_players(upstream, {"Amy": payload})
    player.post(f"/accounts/{player.account_id}/sync")
    with fresh.http.app.state.services.knowledge.write() as conn:
        for quest, skill, xp, note in [
            ("First", "Farming", 100, ""),
            ("Second", "Farming", 300, ""),
            ("Third", "Farming", 400, ""),
            ("Fourth", "Farming", 600, ""),
            ("Fifth", "Farming", 5000, ""),
            ("First", "Any", 500, "500 XP in any skill, 250 XP if elite"),
            ("Second", "Any", 900, "XP lamp in any skill except Invention"),
            ("Second", "Combat", 200, "Combat lamp excluding Necromancy"),
            ("Fourth", "Any", 5000, "Lamp"),
            ("Third", "Any", 5000, "Lamp"),
        ]:
            conn.execute(
                "INSERT INTO quest_xp_rewards(page_name,quest_key,quest_name,skill,"
                "xp,is_lamp,notes)"
                " VALUES(?,?,?,?,?,?,?)",
                (quest, quest_key(quest), quest, skill, xp, bool(note), note),
            )
        conn.execute(
            "INSERT INTO quest_quick_guides(quest_page,guide_title,content_hash,parser_version,"
            " requirements_json,sections_json,steps_json,origin,fetched_at)"
            " VALUES ('Fifth','Fifth','x',1,?,'[]','[]','test','now')",
            (
                json.dumps(
                    {
                        "skills": [
                            {"skill": "Mining", "level": 80},
                            {"skill": "Farming", "level": 20},
                        ]
                    }
                ),
            ),
        )
    overview = player.get("/skilling/overview")
    assert overview["total_level"] == 104
    assert overview["lowest_skills"] == ["Farming", "Construction"]
    summary = next(s for s in overview["skills"] if s["skill"] == "Farming")
    assert summary["ready_quest_xp_count"] == 2
    assert summary["ready_quest_xp_total"] == 400
    assert summary["close_unlocks_count"] == 1
    assert summary["primary_guide"]["page"] == "Farming training"
    detail = player.get("/skilling/Farming")
    rewards = detail["quest_xp"]
    assert [(r["status"], r["xp"]) for r in rewards["ready_now"]] == [
        ("ready", 300),
        ("started", 100),
    ]
    assert [r["xp"] for r in rewards["close_to_unlock"]] == [600, 5000]
    assert "Needs 80 Mining (have 70)" in rewards["close_to_unlock"][1]["missing_requirements"]
    assert [r["xp"] for r in rewards["choice_lamps"]] == [900, 500]
    elite = player.get("/skilling/Invention")["quest_xp"]
    assert [r["xp"] for r in elite["choice_lamps"]] == [250]
    attack = player.get("/skilling/Attack")["quest_xp"]
    assert not attack["ready_now"]
    assert [r["xp"] for r in attack["choice_lamps"]] == [900, 500, 200]
    assert not player.get("/skilling/Necromancy")["quest_xp"]["ready_now"]
    unlocks = {u["title"]: u for u in detail["key_unlocks"]}
    assert unlocks["Player-Owned Farm"]["missing"] == ["20 Construction (have 17)"]
    assert unlocks["Magic secateurs"]["status"] == "unlocked"
    assert unlocks["Prifddinas"]["status"] == "later"

    # Twelve closer quests should never push the biggest reward out of sight.
    with fresh.http.app.state.services.knowledge.write() as conn:
        for n in range(12):
            title = f"Another {n}"
            conn.execute(
                "INSERT INTO quest_quick_guides(quest_page,guide_title,content_hash,parser_version,"
                " requirements_json,sections_json,steps_json,origin,fetched_at)"
                " VALUES (?,?,'x',1,?,'[]','[]','test','now')",
                (title, title, json.dumps({"skills": [{"skill": "Mining", "level": 80}]})),
            )
            conn.execute(
                "INSERT INTO quest_xp_rewards(page_name,quest_key,quest_name,skill,xp,is_lamp)"
                " VALUES(?,?,?,'Farming',100,0)",
                (title, quest_key(title), title),
            )
    locked = player.get("/skilling/Farming")["quest_xp"]
    assert len(locked["close_to_unlock"]) == 12
    assert [r["xp"] for r in locked["more_locked"]] == [5000, 100]


def test_methods_use_the_location_gates_and_fish_drops(
    fresh: Client, upstream: FakeUpstream
) -> None:
    player = fresh.add_account("Amy", "hardcore_ironman")
    serve_players(
        upstream,
        {
            "Amy": player_payload(
                {"Mining": 50, "Fishing": 20, "Archaeology": 10, "Farming": 5},
                {"Heroes' Quest": "COMPLETED"},
            )
        },
    )
    with fresh.http.app.state.services.knowledge.write() as conn:
        for skill, page, level, place, needs in [
            ("Mining", "Gold rocks", 40, "Varrock", []),
            ("Mining", "Coal rocks", 30, "Wilderness", []),
            ("Mining", "Ore", 45, "Heroes' Guild", []),
            ("Mining", "Higher ore", 55, "Trahaearn district", []),
            (
                "Mining",
                "Ore",
                50,
                "Resource dungeon",
                [{"kind": "skill", "name": "Dungeoneering", "level": 15}],
            ),
            ("Mining", "Ore", 65, "Falador", []),
            ("Mining", "Ore", 66, "Edgeville", []),
            ("Fishing", "Fishing spot", None, "Lumbridge", []),
            ("Archaeology", "Dig", 10, "Varrock", []),
        ]:
            conn.execute(
                "INSERT INTO resource_nodes(source_page,item_name,item_key,skill,level,location,"
                " location_page,is_inside,map_id,plane,needs_json,is_members_only)"
                " VALUES(?,?,?, ?,?,?,?,1,28,0,?,0)",
                (page, page, page.lower(), skill, level, place, place, json.dumps(needs)),
            )
        conn.execute(
            "INSERT INTO drops(page_name,item_name,drop_json,source_hash)"
            " VALUES('Fishing spot','Trout',?,'x')",
            (json.dumps({"Drop type": ["Fishing"], "Drop level": [[20]]}),),
        )
        conn.executemany(
            "INSERT INTO farming_crops(page_name,crop_name,crop_key,seed_name,"
            "seed_key,level,patch_type)"
            " VALUES('Seed',?,'crop','Seed','seed',?,'Herb')",
            [(f"Crop {i}", i) for i in range(1, 22)],
        )
    crops = player.get("/skilling/Farming")["methods"]
    assert not crops["available_now"]
    assert len(crops["upcoming_soon"]) == 8
    player.post(f"/accounts/{player.account_id}/sync")
    methods = player.get("/skilling/Mining")["methods"]
    ready = methods["available_now"]
    assert [r["level"] for r in ready] == [45, 40, 30]
    assert ready[1]["nearest_travel"]["place"] == "Varrock"
    assert ready[2]["risk"]["warn"]
    assert [r["levels_away"] for r in methods["upcoming_soon"]] == [15]
    blocked = {r["location"]: r["missing_requirements"] for r in methods["worth_unlocking"]}
    assert "Completed: Plague's End" in blocked["Trahaearn district"]
    assert "15 Dungeoneering" in blocked["Resource dungeon"]
    assert player.get("/skilling/Fishing")["methods"]["available_now"][0]["name"] == "Trout"
    assert player.get("/skilling/Archaeology")["methods"]["available_now"][0]["name"] == "Dig"
    crops = player.get("/skilling/Farming")["methods"]
    assert crops["available_now"][0]["level"] == 5
    assert crops["upcoming_soon"][-1]["level"] == 20
    free = fresh.add_account("Free", is_members=False)
    serve_players(upstream, {"Free": player_payload({"Farming": 5})})
    free.post(f"/accounts/{free.account_id}/sync")
    crops = free.get("/skilling/Farming")["methods"]
    assert not crops["available_now"]
    assert "Members only" in crops["worth_unlocking"][0]["missing_requirements"]


def test_fishing_excludes_incidental_drops_groups_and_limits_spots(
    fresh: Client, upstream: FakeUpstream
) -> None:
    player = fresh.add_account("Amy")
    serve_players(upstream, {"Amy": player_payload({"Fishing": 30})})
    player.post(f"/accounts/{player.account_id}/sync")
    with fresh.http.app.state.services.knowledge.write() as conn:
        conn.executemany(
            "INSERT INTO resource_nodes(source_page,item_name,item_key,skill,location,"
            "location_page,is_inside,map_id,plane,is_members_only)"
            " VALUES('Net','Net','net','Fishing',?,?,1,28,0,0)",
            [
                (place, place)
                for place in ["Lumbridge", "Lumbridge", "Varrock", "Prifddinas", "Wilderness"]
            ],
        )

        def drop(name: str, level: int) -> None:
            conn.execute(
                "INSERT INTO drops(page_name,item_name,drop_json,source_hash)"
                " VALUES('Net',?,?,'x')",
                (name, json.dumps({"Drop type": ["fishing"], "Drop level": [[level]]})),
            )

        for name in [
            "Sealed clue scroll (hard)",
            "Casket",
            "Forgotten painting piece (1)",
            "Mimic kill token",
            "Leather boots",
            "Raw trout",
            "Raw trout",
        ]:
            drop(name, 20)
        drop("Leaping salmon", 35)
    methods = player.get("/skilling/Fishing")["methods"]
    assert [m["name"] for m in methods["available_now"]] == ["Raw trout"]
    trout = methods["available_now"][0]
    assert trout["location"] == "Lumbridge"
    assert trout["other_places"] == [{"location": "Varrock", "place_name": "Varrock"}]
    assert [m["name"] for m in methods["upcoming_soon"]] == ["Leaping salmon"]
    assert {m["name"] for m in methods["worth_unlocking"]} == {"Leaping salmon", "Raw trout"}
    with fresh.http.app.state.services.knowledge.write() as conn:
        for i in range(40):
            drop(f"Raw fish {i}", 29)
            drop(f"Raw upcoming {i}", 31)
    methods = player.get("/skilling/Fishing")["methods"]
    for rows in methods.values():
        assert len(rows) == len({row["name"] for row in rows}) == 30


def test_farming_alternative_patches_quest_gates_and_hardcore_risk(
    fresh: Client, upstream: FakeUpstream
) -> None:
    player = fresh.add_account("Amy", "hardcore_ironman")
    quest = "Forgettable Tale of a Drunken Dwarf"
    serve_players(upstream, {"Amy": player_payload({"Farming": 94}, {quest: "NOT_STARTED"})})
    player.post(f"/accounts/{player.account_id}/sync")
    with fresh.http.app.state.services.knowledge.write() as conn:
        conn.executemany(
            "INSERT INTO farming_crops(page_name,crop_name,crop_key,seed_name,seed_key,"
            "level,patch_type)"
            " VALUES('Seed',?,'crop',?,'seed',?,?)",
            [
                ("Raw cave potato", "Cave potato seed", 1, "Farming patch (Dungeoneering)"),
                ("Grimy aloe", "Aloe seed", 29, "Daemonheim"),
                ("Grimy bloodweed", "Bloodweed seed", 57, "Herb patch (Wilderness)"),
                ("Limpwurt root", "Limpwurt seed", 26, "Flower patch, Flower patch (Wilderness)"),
                ("Crystal tree blossom", "Crystal acorn", 94, "Crystal tree patch"),
                ("Kelda hops", "Kelda seed", 17, "Kelda hops patch"),
                ("Harmony moss", "Harmony moss seed", 75, "Harmony pillar"),
                ("Herb", "Seed", 1, "Herb patch (Harmony Island)"),
                ("Crop", "Seed", 1, "Menaphos"),
            ],
        )
    methods = player.get("/skilling/Farming")["methods"]
    assert not methods["upcoming_soon"]
    wild, safe = methods["available_now"]
    assert wild["name"] == "Grimy bloodweed"
    assert wild["risk"]["level"] == "dangerous"
    assert wild["risk"]["warn"]
    assert safe["name"] == "Limpwurt root"
    assert safe["location"] == "Flower patch"
    assert safe["risk"]["level"] == "none_known"
    assert not safe["risk"]["warn"]
    blocked = {m["name"]: " ".join(m["missing_requirements"]) for m in methods["worth_unlocking"]}
    assert len(blocked) == 5
    assert "Plague's End" in blocked["Crystal tree blossom"]
    assert "Plague's End" in blocked["Harmony moss"]
    assert quest in blocked["Kelda hops"]
    assert "The Great Brain Robbery" in blocked["Herb"]
    assert "The Jack of Spades" in blocked["Crop"]
    serve_players(
        upstream,
        {"Amy": player_payload({"Farming": 94}, {quest: "STARTED", "Plague's End": "COMPLETED"})},
    )
    player.post(f"/accounts/{player.account_id}/sync")
    available = player.get("/skilling/Farming")["methods"]["available_now"]
    assert {"Kelda hops", "Crystal tree blossom"} <= {m["name"] for m in available}


def test_manual_milestones_persist_per_character_and_keep_synced_gates(
    fresh: Client, upstream: FakeUpstream
) -> None:
    player = fresh.add_account("Amy")
    second = fresh.add_account("Bob")
    levels = {"Crafting": 40, "Divination": 34, "Archaeology": 40, "Fletching": 52}
    serve_players(upstream, {"Amy": player_payload(levels)})
    player.post(f"/accounts/{player.account_id}/sync")

    def milestone(skill: str, title: str, character: Client = player) -> dict:
        return next(
            u for u in character.get(f"/skilling/{skill}")["key_unlocks"] if u["title"] == title
        )

    assert milestone("Crafting", "Crafting Guild")["status"] == "unlocked"
    assert milestone("Divination", "Guthixian Cache")["missing"] == ["35 Divination (have 34)"]
    path = f"/accounts/{player.account_id}/unlocks"
    item = milestone("Archaeology", "Research teams")
    key = item["unlock_key"]
    assert key == "skilling:research-teams"
    assert item["status"] == "close"
    assert item["unlock_state"] == "unknown"
    player.put(path, **{key: True, "skilling:broad-arrows": True})
    player.post(f"/accounts/{player.account_id}/sync")
    saved = milestone("Archaeology", "Research teams")
    assert saved["status"] == "unlocked"
    assert saved["unlock_state"] == "yes"
    assert not saved["missing"]
    assert milestone("Fletching", "Broad arrows")["missing"] == ["Completed: Smoking Kills"]
    assert milestone("Archaeology", "Research teams", second)["unlock_state"] == "unknown"
    player.put(path, **{key: False})
    revoked = milestone("Archaeology", "Research teams")
    assert revoked["status"] == "close"
    assert revoked["unlock_state"] == "no"
    assert revoked["missing"] == item["missing"]
