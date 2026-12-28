"""Ways to a square on the map: how far, which way, and which of them to show first."""

import math
from collections.abc import Callable

import pytest

from rs3_workbench.adapters.jagex_platform import QuestProgress, SkillLevel
from rs3_workbench.config import REPO_ROOT
from rs3_workbench.core.accounts import Account
from rs3_workbench.core.maps import Coords, GameMaps
from rs3_workbench.core.travel import TravelOption, TravelResolver
from rs3_workbench.curated import Teleport, load_maps, publish_curated, read_teleports
from rs3_workbench.db.connection import Database
from tests.fakes import Client

LIBRARY = (3209, 3495)

Resolve = Callable[..., list[TravelOption]]


@pytest.fixture(scope="module")
def maps() -> GameMaps:
    return load_maps(REPO_ROOT / "docs")


@pytest.fixture(scope="module")
def curated() -> dict[str, Teleport]:
    return {t.id: t for t in read_teleports(REPO_ROOT / "docs" / "teleports.yaml")}


def account(*unlocked: str, locked: tuple[str, ...] = ()) -> Account:
    answers = {key: True for key in unlocked} | {key: False for key in locked}
    return Account(
        id="a",
        rsn="A",
        account_mode="main",
        is_members=True,
        unlocks=answers,
        created_at="2026-12-28T00:00:00Z",
    )


def teleport(name: str, x: float, y: float, *, kind: str = "spell", **more: object) -> Teleport:
    return Teleport.model_validate(
        {
            "id": name,
            "name": name,
            "kind": kind,
            "page": name,
            "destination": name,
            "is_members": False,
            "areas": [name],
            "unlock_requirements": [{"manual": name, "label": name}],
            "coords": {"x": x, "y": y},
            **more,
        }
    )


@pytest.fixture
def near(knowledge: Database, maps: GameMaps) -> Callable[..., Resolve]:
    def with_teleports(*teleports: Teleport) -> Resolve:
        with knowledge.write() as conn:
            publish_curated(conn, list(teleports), [])
        return TravelResolver(knowledge, maps).for_spot

    return with_teleports


# ----------------------------------------------------------------------------- the curated data


def test_every_lodestone_and_nearly_every_teleport_says_where_it_leads(
    curated: dict[str, Teleport], maps: GameMaps
) -> None:
    lodestones = [t for t in curated.values() if t.kind == "lodestone"]
    assert len(lodestones) == 29
    # The one that goes wherever the player has set it to.
    assert [t.id for t in curated.values() if t.coords is None] == ["passage-of-the-abyss"]
    assert all(t.is_free for t in lodestones)
    for t in curated.values():
        if t.coords:
            assert not maps.name(t.coords.map_id).startswith("Map "), t.id


@pytest.mark.parametrize(
    ("teleport_id", "at"),
    [  # as they are on the wiki
        ("lodestone-varrock", (3213, 3376, 0, 28)),
        ("lodestone-fort-forinthry", (3298, 3528, 0, 28)),
        ("lodestone-anachronia", (5430, 2338, 0, -1)),
        ("lodestone-city-of-um", (1083, 1768, 1, -1)),
        ("lodestone-wendlewick", (4165, 3312, 0, 28)),
        ("spell-varrock", (3211, 3434, 0, 28)),
        ("tokkul-zo", (4672, 5154, 0, 12)),
    ],
)
def test_where_some_of_them_lead(
    curated: dict[str, Teleport], teleport_id: str, at: tuple[int, int, int, int]
) -> None:
    coords = curated[teleport_id].coords
    assert coords
    assert (coords.x, coords.y, coords.plane, coords.map_id) == at


@pytest.mark.parametrize(
    "coords", [{"x": 1}, {"x": 1, "y": math.nan}, {"x": 1, "y": 2, "plane": 4}, {"x": 1, "z": 2}]
)
def test_coordinates_that_make_no_sense_are_refused(coords: dict[str, float]) -> None:
    with pytest.raises(ValueError, match="coords"):
        teleport("Bad", 0, 0, coords=coords)


@pytest.mark.parametrize(
    ("map_id", "name"),
    [
        (28, "RuneScape Surface"),
        (231, "Prifddinas"),
        (-1, "RuneScape World"),
        (677, "New Varrock"),
        (12, "TzHaar City"),
        (99_999, "Map 99999"),
    ],
)
def test_maps_have_names(maps: GameMaps, map_id: int, name: str) -> None:
    assert maps.name(map_id) == name


@pytest.mark.parametrize(
    ("at", "name"),
    [
        ((3209, 3215), "RuneScape Surface"),
        ((5430, 2338), "RuneScape Surface"),  # Anachronia, which that has drawn in
        ((1083, 1768), "Underworld"),
        ((3251, 9517), "Tears Of Guthix cavern"),
        ((2885, 4372), "Corporeal Beast's Lair"),  # within the surface map's bounds, but not on it
        ((6399, 1), "RuneScape World"),
    ],
)
def test_a_piece_of_the_uncut_grid_goes_by_the_map_it_is_on(
    maps: GameMaps, at: tuple[int, int], name: str
) -> None:
    assert maps.name_at(Coords(x=at[0], y=at[1], map_id=-1)) == name


def test_without_the_file_maps_go_by_their_numbers(tmp_path) -> None:  # type: ignore[no-untyped-def]
    assert load_maps(tmp_path).name(28) == "Map 28"


# ------------------------------------------------------------------------- how far and which way


@pytest.mark.parametrize(
    ("east", "north", "direction"),
    [
        (0, 100, "N"),
        (100, 100, "NE"),
        (100, 0, "E"),
        (100, -100, "SE"),
        (0, -100, "S"),
        (-100, -100, "SW"),
        (-100, 0, "W"),
        (-100, 100, "NW"),
        (30, 100, "N"),
        (50, 100, "NE"),
        (-100, -1, "W"),
        (2, -2, "here"),
        (0, 0, "here"),
    ],
)
def test_the_way_is_from_where_one_lands(
    near: Callable[..., Resolve], east: int, north: int, direction: str
) -> None:
    (option,) = near(teleport("T", 3000, 3000))(account(), 3000 + east, 3000 + north)
    assert option.direction == direction
    assert option.distance_tiles == round(math.hypot(east, north))


def test_running_covers_two_tiles_a_tick(near: Callable[..., Resolve]) -> None:
    (option,) = near(teleport("T", 3000, 3000))(account(), 3000, 3121)
    assert (option.distance_tiles, option.walk_seconds, option.direction) == (121, 36, "N")


def test_the_nearest_ways_to_varrock_library(
    near: Callable[..., Resolve], curated: dict[str, Teleport]
) -> None:
    has = account("lodestone:varrock", "lodestone:edgeville", "lodestone:lumbridge")
    options = near(*curated.values())(has, *LIBRARY)
    assert [(o.name, o.distance_tiles) for o in options[:4]] == [
        ("Spirit tree – Grand Exchange", 29),
        ("Varrock lodestone", 119),
        ("Ring of wealth – Grand Exchange", 56),
        ("Varrock Teleport", 61),
    ]
    assert len(options) == 8


EDMOND = (2568, 3333)  # in his garden in East Ardougne, where Plague City starts


def quests(statuses: dict[str, str]) -> dict[str, QuestProgress]:
    return {
        title: QuestProgress.model_validate({"quest_id": number, "title": title, "status": status})
        for number, (title, status) in enumerate(statuses.items())
    }


def in_plague_city(*unlocked: str, locked: tuple[str, ...] = ()) -> Account:
    """Synced, and with the Magic for Varrock Teleport. Nobody has said which lodestones work."""
    return account(*unlocked, locked=locked).model_copy(
        update={
            "skills": {"Magic": SkillLevel(level=55, xp=170_000)},
            "quests": quests({"Tree Gnome Village": "COMPLETED", "Plague City": "NOT_STARTED"}),
        }
    )


def test_a_lodestone_nobody_confirmed_beats_a_spell_that_leads_across_the_continent(
    near: Callable[..., Resolve], curated: dict[str, Teleport]
) -> None:
    options = near(*curated.values())(in_plague_city(), *EDMOND)
    assert [(o.name, o.distance_tiles, o.direction, o.availability) for o in options[:2]] == [
        ("Spirit tree – Battlefield of Khazard", 75, "N", "available"),
        ("Ardougne lodestone", 67, "W", "unknown"),
    ]
    assert "Varrock Teleport" not in {o.name for o in options}
    assert max(o.distance_tiles or 0 for o in options) <= 300
    # Its quest isn't done, and it would save nothing.
    assert "Ardougne Teleport" not in {o.name for o in options}


def test_once_confirmed_that_lodestone_is_the_best_of_all(
    near: Callable[..., Resolve], curated: dict[str, Teleport]
) -> None:
    resolve = near(*curated.values())
    assert resolve(in_plague_city("lodestone:ardougne"), *EDMOND)[0].name == "Ardougne lodestone"
    hasnt = resolve(in_plague_city(locked=("lodestone:ardougne",)), *EDMOND)
    assert "Ardougne lodestone" not in {o.name for o in hasnt}


# --------------------------------------------------------------------------- which of them first


@pytest.mark.parametrize(
    ("mine_tiles", "first"), [(500, "Unknown"), (106, "Unknown"), (104, "Mine"), (30, "Mine")]
)
def test_what_is_confirmed_wins_when_it_is_nearly_as_close(
    near: Callable[..., Resolve], mine_tiles: int, first: str
) -> None:
    resolve = near(teleport("Unknown", 3000, 3060), teleport("Mine", 3000, 3000 + mine_tiles))
    options = resolve(account("Mine"), 3000, 3000)
    assert [o.name for o in options] == [first, "Mine" if first == "Unknown" else "Unknown"]


def test_what_is_locked_comes_last_and_only_if_it_is_much_closer(
    near: Callable[..., Resolve],
) -> None:
    locked = {"Closest": 10, "Closer": 20, "Close": 30, "Hardly closer": 80}
    resolve = near(
        *(teleport(name, 3000, 3000 + tiles) for name, tiles in locked.items()),
        teleport("Unknown", 3000, 3100),
        teleport("Mine", 3000, 3190),
    )
    options = resolve(account("Mine", locked=tuple(locked)), 3000, 3000)
    assert [o.name for o in options] == ["Unknown", "Mine", "Closest", "Closer"]
    only_hardly = near(teleport("Hardly closer", 3000, 3080), teleport("Unknown", 3000, 3100))
    options = only_hardly(account(locked=("Hardly closer",)), 3000, 3000)
    assert [o.name for o in options] == ["Unknown"]


@pytest.mark.parametrize(
    ("tiles", "is_listed"), [(74.4, True), (74.6, True), (75, False), (75.2, False)]
)
def test_how_much_a_shortcut_saves_is_not_rounded(
    near: Callable[..., Resolve], tiles: float, is_listed: bool
) -> None:
    resolve = near(teleport("Shortcut", 3000, 3000 + tiles), teleport("Unknown", 3000, 3100))
    player = account(locked=("Shortcut",))
    options = [o.name for o in resolve(player, 3000, 3000)]
    assert options == ["Unknown", *(["Shortcut"] if is_listed else [])]
    assert [o.name for o in resolve(player, 3000, 3000, limit=1)] == ["Unknown"]


def test_if_nothing_can_be_used_the_nearest_locked_ones_are_listed(
    near: Callable[..., Resolve],
) -> None:
    resolve = near(*(teleport(f"T{i}", 3000, 3000 + i) for i in (30, 10, 20)))
    player = account(locked=("T10", "T20", "T30"))
    assert [o.name for o in resolve(player, 3000, 3000)] == ["T10", "T20"]
    assert [o.name for o in resolve(player, 3000, 3000, limit=1)] == ["T10"]


@pytest.mark.parametrize(
    ("within", "beyond", "listed"),
    [
        ((100, 150, 290), (301, 400), (100, 150, 290)),
        ((100, 150), (301, 400), (100, 150, 301)),
        ((199,), (301, 400, 500), (199, 301, 400)),
        ((210,), (301, 400, 500), (210, 301, 400, 500)),  # nothing is close, so all may help
        ((), (301, 400, 500, 600), (301, 400, 500, 600)),
    ],
)
def test_the_list_is_not_padded_with_what_leads_to_other_regions(
    near: Callable[..., Resolve],
    within: tuple[int, ...],
    beyond: tuple[int, ...],
    listed: tuple[int, ...],
) -> None:
    resolve = near(*(teleport(f"T{tiles}", 3000, 3000 + tiles) for tiles in (*beyond, *within)))
    options = resolve(account(), 3000, 3000)
    assert tuple(o.distance_tiles for o in options) == listed


@pytest.mark.parametrize(
    ("spell_tiles", "first"), [(90, "Lodestone"), (81, "Lodestone"), (79, "Spell"), (20, "Spell")]
)
def test_a_lodestone_wins_when_it_is_nearly_as_close(
    near: Callable[..., Resolve], spell_tiles: int, first: str
) -> None:
    resolve = near(
        teleport("Spell", 3000, 3000 + spell_tiles),
        teleport("Lodestone", 3000, 2900, kind="lodestone"),
    )
    options = resolve(account("Spell", "Lodestone"), 3000, 3000)
    assert options[0].name == first
    assert {o.name: o.distance_tiles for o in options} == {"Spell": spell_tiles, "Lodestone": 100}


def test_so_does_an_item_that_never_runs_out(near: Callable[..., Resolve]) -> None:
    resolve = near(
        teleport("Necklace", 3000, 3090, kind="enchanted_jewellery"),
        teleport("Limited cloak", 3000, 3100, kind="achievement_reward"),
        teleport("Cloak", 3000, 3105, kind="achievement_reward", is_unlimited=True),
    )
    options = resolve(account("Necklace", "Limited cloak", "Cloak"), 3000, 3000)
    assert [o.name for o in options] == ["Cloak", "Necklace", "Limited cloak"]


def test_shortcuts_worth_unlocking_are_never_crowded_out(near: Callable[..., Resolve]) -> None:
    mine = [teleport(f"Mine {i}", 3000, 3100 + i) for i in range(12)]
    resolve = near(*mine, teleport("Shortcut", 3000, 3010))
    has = account(*(t.name for t in mine), locked=("Shortcut",))
    options = [o.name for o in resolve(has, 3000, 3000)]
    assert options == [*(f"Mine {i}" for i in range(7)), "Shortcut"]
    options = [o.name for o in resolve(has, 3000, 3000, limit=3)]
    assert options == ["Mine 0", "Mine 1", "Shortcut"]


# --------------------------------------------------------------------------------- other maps


def test_prifddinas_is_a_part_of_the_surface(
    near: Callable[..., Resolve], curated: dict[str, Teleport]
) -> None:
    resolve = near(curated["lodestone-prifddinas"], curated["lodestone-tirannwn"])
    for map_id in (231, 28, -1):
        options = resolve(account(), 2220, 3330, 1, map_id)
        assert [o.id for o in options] == ["lodestone-prifddinas", "lodestone-tirannwn"]
        assert options[0].coords
        # On the map that is being looked at, so that both can be drawn on it.
        assert options[0].coords.map_id == map_id
        assert options[0].distance_tiles == 33


def test_anachronia_is_elsewhere_on_the_surface_map(
    near: Callable[..., Resolve], curated: dict[str, Teleport]
) -> None:
    resolve = near(curated["lodestone-anachronia"], curated["ring-of-kinship"])
    on_surface, on_grid = (
        resolve(account(), x, y, 0, map_id)
        for x, y, map_id in [(3924, 4274, 28), (3924 + 1536, 4274 - 1920, -1)]
    )
    assert [o.distance_tiles for o in on_surface] == [34]  # and nobody walks there from Daemonheim
    assert [o.distance_tiles for o in on_grid] == [34]
    assert on_surface[0].coords == Coords(x=3894, y=4258, map_id=28)
    assert on_grid[0].coords == Coords(x=5430, y=2338, map_id=-1)
    assert [o.id for o in resolve(account(), 3400, 3700)] == ["ring-of-kinship"]


def test_the_underworld_is_the_same_on_its_own_map(
    near: Callable[..., Resolve], curated: dict[str, Teleport]
) -> None:
    resolve = near(curated["lodestone-city-of-um"], curated["lodestone-varrock"])
    for map_id in (-1, 742):
        (option,) = resolve(account(), 1088, 1778, 1, map_id)
        assert (option.id, option.distance_tiles) == ("lodestone-city-of-um", 11)


def test_underground_it_goes_by_what_the_text_mentions(
    near: Callable[..., Resolve], curated: dict[str, Teleport]
) -> None:
    has = account("lodestone:falador", "item:skills-necklace", "lodestone:varrock")
    options = near(*curated.values())(
        has, 3045, 9746, 0, 18, location_text="Mining Guild. Dwarven Mines, Falador"
    )
    assert options[0].name == "Skills necklace – Mining Guild"
    assert "Falador lodestone" in {o.name for o in options}
    assert "Varrock lodestone" not in {o.name for o in options}
    assert all(o.distance_tiles is o.direction is o.walk_seconds is None for o in options)


def test_underground_measured_ways_come_before_mentioned_ones(
    near: Callable[..., Resolve], curated: dict[str, Teleport]
) -> None:
    resolve = near(*curated.values())
    options = resolve(account(), 4611, 5129, 0, 12, location_text="TzHaar City, Karamja")
    assert [(o.id, o.distance_tiles) for o in options[:2]] == [
        ("fairy-ring-blp", 21),
        ("tokkul-zo", 66),
    ]
    assert options[2].distance_tiles is None
    assert len({o.id for o in options}) == len(options)
    # Having it still counts for more than knowing how far it is.
    assert resolve(account("lodestone:karamja"), 4611, 5129, 0, 12, "Karamja")[0].name == (
        "Karamja lodestone"
    )


@pytest.mark.parametrize("text", ["", "TzHaar City", "TzHaar City, Karamja"])
def test_being_mentioned_brings_nothing_back_that_was_measured_and_passed_over(
    near: Callable[..., Resolve], curated: dict[str, Teleport], text: str
) -> None:
    done = {"The Elder Kiln": "NOT_STARTED", "A Fairy Tale II - Cure a Queen": "COMPLETED"}
    player = account().model_copy(update={"quests": quests(done)})
    options = near(*curated.values())(player, 4622, 5147, 0, 12, location_text=text)
    # On that ring already, TokKul-Zo and its quest would only lead away from there.
    assert (options[0].id, options[0].distance_tiles) == ("fairy-ring-blp", 0)
    assert "tokkul-zo" not in {o.id for o in options}
    assert ("lodestone-karamja" in {o.id for o in options}) == ("Karamja" in text)


def test_underground_the_nearest_stay_in_order_and_are_never_crowded_out(
    near: Callable[..., Resolve],
) -> None:
    cave = {"map_id": 12, "y": 5129}
    resolve = near(
        teleport("Close", 0, 0, coords={"x": 4620, **cave}),
        teleport("Mine", 0, 0, coords={"x": 4800, **cave}),
        *(teleport(f"Above {i}", 3000, 3000, areas=["Karamja"]) for i in range(9)),
    )
    above = [f"Above {i}" for i in range(9)]
    at = (4611, 5129, 0, 12, "Karamja")
    assert [o.name for o in resolve(account("Mine"), *at)] == ["Close", "Mine", *above[:6]]
    options = [o.name for o in resolve(account(*above), *at)]
    assert options == [*above[:6], "Close", "Mine"]


def test_teleports_without_coordinates_only_go_by_name(near: Callable[..., Resolve]) -> None:
    resolve = near(teleport("Falador", 0, 0, coords=None))
    assert resolve(account(), *LIBRARY) == []
    assert [o.name for o in resolve(account(), *LIBRARY, location_text="In Falador")] == ["Falador"]


# ---------------------------------------------------------------------------------- the API


def test_ways_to_a_square(client: Client) -> None:
    player = client.add_account("Main A")
    player.put(f"/accounts/{player.account_id}/unlocks", **{"lodestone:varrock": True})
    ways = player.get("/travel/near", x=3209, y=3480)
    first = next(way for way in ways if way["availability"] == "available")
    assert first["id"] == "lodestone-varrock"
    assert (first["distance_tiles"], first["direction"], first["walk_seconds"]) == (104, "N", 31)
    assert first["coords"] == {"x": 3213, "y": 3376, "plane": 0, "map_id": 28}
    assert player.get("/travel/near", x=9, y=158, map_id=36) == []
    assert player.get("/travel/near", x=9, y=158, map_id=36, text="Barbarian Outpost")


@pytest.mark.parametrize(
    "asked",
    [
        {"x": 1},
        {"x": "nan", "y": 1},
        {"x": "inf", "y": 1},
        {"x": -1, "y": 1},
        {"x": 1, "y": 20_001},
        {"x": 1, "y": 1, "plane": 4},
        {"x": 1, "y": 1, "map_id": -2},
        {"x": 1, "y": 1, "text": "x" * 1001},
    ],
)
def test_squares_that_can_not_be(client: Client, asked: dict[str, object]) -> None:
    client.add_account("Main A").get("/travel/near", 422, **asked)


def test_a_search_does_not_claim_to_know_a_distance(client: Client) -> None:
    (option, *_) = client.add_account("Main A").get("/travel", q="Prifddinas")
    assert option["distance_tiles"] is option["direction"] is option["walk_seconds"] is None
    assert option["coords"]["map_id"] == 28


# ----------------------------------------------------------------- what only the player can say


def unlocks_of(player: Client) -> dict[str, dict[str, object]]:
    return {unlock["key"]: unlock for unlock in player.get("/travel/unlocks")}


def test_everything_that_only_the_player_knows_is_listed_once(
    client: Client, curated: dict[str, Teleport]
) -> None:
    listed = client.add_account("Main A").get("/travel/unlocks")
    asked_for = {r.manual for t in curated.values() for r in t.unlock_requirements if r.manual}
    assert {unlock["key"] for unlock in listed} == asked_for
    assert len(listed) == len(asked_for)
    groups = [unlock["group"] for unlock in listed]
    assert groups == ["lodestone"] * 28 + ["item"] * (len(listed) - 28)  # Lumbridge's always works
    assert listed[0] == {
        "key": "lodestone:al-kharid",
        "label": "Al Kharid lodestone",
        "group": "lodestone",
        "answer": None,
        "reachable": "met",
        "requirements": [],
    }


def test_an_answer_shows_up_in_the_list_and_among_the_ways(client: Client) -> None:
    player = client.add_account("Main A")
    keys = ("lodestone:ardougne", "lodestone:yanille", "lodestone:varrock")
    answers = dict(zip(keys, (True, False, None), strict=True))
    player.put(f"/accounts/{player.account_id}/unlocks", **answers)
    unlocks = unlocks_of(player)
    assert {key: unlocks[key]["answer"] for key in keys} == answers
    ways = {way["id"]: way["availability"] for way in player.get("/travel/near", x=2568, y=3333)}
    assert ways["lodestone-ardougne"] == "available"
    assert client.add_account("Main B").get("/travel/unlocks")[3]["answer"] is None


def test_what_a_character_can_not_have_yet_says_why(
    knowledge: Database, curated: dict[str, Teleport]
) -> None:
    with knowledge.write() as conn:
        publish_curated(conn, list(curated.values()), [])
    unlocks = {u.key: u for u in TravelResolver(knowledge).unlocks(in_plague_city())}
    assert unlocks["lodestone:ardougne"].reachable == "met"
    # In the list of quests is what Jagex has, and these two aren't in it.
    assert unlocks["lodestone:prifddinas"].reachable == "unknown"
    done = {"Plague's End": "NOT_STARTED", "The Jack of Spades": "STARTED"}
    player = account().model_copy(update={"quests": quests(done)})
    unlocks = {u.key: u for u in TravelResolver(knowledge).unlocks(player)}
    assert unlocks["lodestone:prifddinas"].reachable == "unmet"
    assert [r.label for r in unlocks["lodestone:prifddinas"].requirements] == [
        "Completed: Plague's End"
    ]
    assert unlocks["lodestone:menaphos"].reachable == "met"  # started is enough for that one
    # Only one of the places that this ring leads to needs a quest.
    assert unlocks["item:ring-of-slaying"].reachable == "met"
    free = player.model_copy(update={"is_members": False})
    unlocks = {u.key: u for u in TravelResolver(knowledge).unlocks(free)}
    assert unlocks["lodestone:ardougne"].reachable == "unmet"
    assert unlocks["lodestone:falador"].reachable == "met"


def test_unlocks_are_those_of_a_character_there_is(client: Client) -> None:
    client.get("/travel/unlocks", 404, account_id="nobody")
