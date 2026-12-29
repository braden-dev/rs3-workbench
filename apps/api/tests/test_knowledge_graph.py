"""What lies around, grows, is sold, mined and dug up where, and who can get there.

``fixtures/knowledge_graph.json`` has rows and page sections as the wiki serves them.
"""

import json
import sqlite3
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from rs3_workbench.adapters.wiki_bucket import BUCKETS
from rs3_workbench.adapters.wiki_catalogues import (
    CATALOGUES,
    CatalogueClient,
    _first_pin,
    parse_spawns,
)
from rs3_workbench.adapters.wiki_needs import parse_needs, parse_place
from rs3_workbench.adapters.wiki_pages import PageSource, WikiPages
from rs3_workbench.config import REPO_ROOT
from rs3_workbench.core.accounts import Account
from rs3_workbench.core.acquisition import DEFAULT_MAX_NODES, AcquisitionResolver
from rs3_workbench.core.maps import GRID, WORLD
from rs3_workbench.core.regions import MAX_DEPTH, Regions
from rs3_workbench.core.requirements import Status
from rs3_workbench.curated import (
    RegionGate,
    load_curated,
    publish_curated,
    read_region_gates,
    read_teleports,
)
from rs3_workbench.db import connection, migrations
from rs3_workbench.db.catalogues import DOWNLOADS, replace_catalogue
from rs3_workbench.db.connection import Database, open_knowledge
from rs3_workbench.db.knowledge import normalise_name, replace_bucket
from rs3_workbench.errors import UpstreamError
from rs3_workbench.modules.quests.xp import XpAmount, amount_for, can_go_on
from rs3_workbench.sync.incremental import NOT_SAVED, WikiSync
from tests.fakes import (
    Client,
    FakeUpstream,
    FakeWiki,
    ScriptedModel,
    player_payload,
    serve_players,
    serve_prices,
)

DATA = json.loads((Path(__file__).parent / "fixtures" / "knowledge_graph.json").read_text("utf-8"))
ITEM = {"is_members_only": True, "tradeable": True, "version_anchor": "DEFAULT"}
ITEMS = [
    {**ITEM, "page_name": "Dwellberries", "item_name": "Dwellberries", "item_id": [2126]},
    {**ITEM, "page_name": "Dwellberry seed", "item_name": "Dwellberry seed", "item_id": [5104]},
    {**ITEM, "page_name": "Adamantite ore", "item_name": "Adamantite ore", "item_id": [449]},
    {**ITEM, "page_name": "Rope", "item_name": "Rope", "item_id": [954]},
]
AMBERFELL = "Secrets of Amberfell"
SEERS = "Seers' Village lodestone"
QUESTS = {
    "Tree Gnome Village": "COMPLETED",
    "The Grand Tree": "COMPLETED",
    AMBERFELL: "NOT_STARTED",
    "Plague's End": "NOT_STARTED",
}
Row = dict[str, Any]


def read(name: str, **changes: list[Row]) -> dict[str, list[Row]]:
    """A catalogue made of the fixture's rows, or of these."""
    catalogue = CATALOGUES[name]
    assert catalogue.read
    return catalogue.read(
        {bucket: changes.get(bucket, DATA["buckets"][bucket]) for bucket in catalogue.buckets}
    )


def spawns_of(text: str, title: str = "Rope") -> list[Row]:
    return parse_spawns(PageSource(title=title, page_id=1, revid=1, text=text))


# ----------------------------------------------------------------------------- the wiki's words


def test_spawns_say_where_and_how_many() -> None:
    (row,) = spawns_of(DATA["pages"]["Dwellberries"], "Dwellberries")
    assert (row["item_name"], row["location"], row["location_page"], row["is_inside"]) == (
        "Dwellberries",
        "McGrubor's Wood",
        "McGrubor's Wood",
        1,
    )
    assert (row["x"], row["y"], row["spawn_count"], row["plane"]) == (2633, 3496, 5, 0)
    assert json.loads(row["coords_json"])[-1] == [2667, 3494]
    assert (row["is_members_only"], row["requirements"], row["needs_json"]) == (1, None, "[]")
    assert row["league_region"] == "Kandarin"


def test_spawns_say_what_they_take() -> None:
    rows = {row["location"]: row for row in spawns_of(DATA["pages"]["Rope"])}
    (need,) = json.loads(rows["Fishing Platform"]["needs_json"])
    assert need == {"kind": "quest", "name": "Sea Slug"}  # all of it, as nothing else is said
    assert rows["Fishing Platform"]["spawn_count"] == 3
    assert (rows["Karamja"]["is_members_only"], rows["Uzer"]["map_id"]) == (0, 605)


def test_spawns_in_any_nesting_but_not_what_is_gone() -> None:
    line = "{{ItemSpawnLine|name=Rope|location=[[Varrock]]|1,2|text=Here}}"
    assert len(spawns_of(f"{{{{Tabs|a={line}|b={line}}}}}")) == 2
    assert spawns_of(f"<!-- {line} -->") == []
    assert spawns_of("{{Infobox Item\n|removal = [[1 May]] [[2020]]\n}}" + line) == []
    assert spawns_of(line.replace("Varrock", "Varrock (historical)")) == []
    (bare,) = spawns_of("{{ItemSpawnLine|location=[[Varrock]]}}")
    assert (bare["item_name"], bare["x"], bare["spawn_count"]) == ("Rope", None, 1)


def test_places_are_told_from_what_is_only_near_them() -> None:
    assert parse_place("[[Varrock]]").is_inside
    inside, near = parse_place("[[Seers' Village|Seers]]"), parse_place("North of [[Varrock]]")
    assert (inside.text, inside.page, inside.is_inside) == ("Seers", "Seers' Village", True)
    assert (near.text, near.page, near.is_inside) == ("North of Varrock", "Varrock", False)


def test_needs_are_read_from_icons_and_words() -> None:
    icon = "[[File:X icon.png|link=X|x25px]]&nbsp;[[The Grand Tree|The Grand Tree]]"
    assert [need.text for need in parse_needs("None")] == []
    assert any("The Grand Tree" in need.text for need in parse_needs(icon))
    fishing = "68 [[File:Fishing-icon.png|21x21px|link=Fishing]] [[Fishing]]"
    (level,) = parse_needs(fishing)
    assert (level.kind, level.name, level.level) == ("skill", "Fishing", 68)


def test_seeds_say_what_grows_from_them() -> None:
    (crop,) = read("farming_crops")["farming_crops"]
    assert crop["crop_key"] == normalise_name("Dwellberries")
    assert (crop["seed_name"], crop["level"], crop["patch_type"]) == (
        "Dwellberry seed",
        36,
        "Bush patch",
    )
    only_xp = [{"page_name": "S", "crop_json": '[{"name":"Tree","skill":"Farming"}]'}]
    assert read("farming_crops", infobox_seed=only_xp)["farming_crops"] == []


def test_shops_and_places_say_what_they_are_in() -> None:
    shops = {row["page_name"]: row for row in read("shops")["shops"]}
    ferns = shops["Fern's Finds"]
    assert (ferns["location_page"], ferns["owner"], ferns["is_members_only"]) == (
        "Amberfell",
        "Fern (Amberfell)",
        1,
    )
    places = {row["page_name"]: row for row in read("locations")["locations"]}
    assert places["Amberfell"]["parent_page"] == "Havenhythe"
    assert "Seers' Village lodestone" in places["McGrubor's Wood"]["teleports_text"]
    assert places["Kandarin"]["parent_page"] is None


def test_all_five_kinds_of_resources() -> None:
    rows = read("resource_nodes")["resource_nodes"]
    mines = {row["location"]: row for row in rows if row["skill"] == "Mining"}
    assert mines.keys() == {"Grand Tree mine", "Rimmington mine", "Trahaearn adamantite mine"}
    assert {row["item_name"] for row in mines.values()} == {"Adamantite ore"}  # infobox_ore
    assert mines["Rimmington mine"]["level"] == 40
    assert mines["Rimmington mine"]["needs_json"] == "[]"
    (need,) = json.loads(mines["Trahaearn adamantite mine"]["needs_json"])  # resource_locations
    assert (need["kind"], need["name"]) == ("quest", "Plague's End")
    assert mines["Trahaearn adamantite mine"]["x"] == 2225  # infobox_mine_location
    fishing = [row for row in rows if row["skill"] == "Fishing"]
    assert {row["location"] for row in fishing} >= {"Living Rock Caverns"}
    assert all(row["x"] and row["map_id"] for row in fishing)
    dug = {row["item_name"]: row for row in rows if row["skill"] == "Archaeology"}
    assert dug["Zarosian insignia"]["location"] == "Kharid-et Dig Site"
    assert dug["Zarosian insignia"]["level"] == 25
    assert "Legatus Maximus figurine (damaged)" in dug


def test_quests_say_what_experience_they_give() -> None:
    tables = read("quest_rewards")
    given = {
        (r["page_name"], r["skill"], r["xp"], r["is_lamp"]) for r in tables["quest_xp_rewards"]
    }
    assert given >= {
        ("Back to my Roots", "Farming", 24000, 0),
        ("Rum Deal", "Farming", 7000, 1),
        ("Dream Mentor", "Magic", 10000, 0),
        ("Dream Mentor", "Combat", 15000, 1),
        ("Troll Stronghold", "Any", 10000, 1),
    }
    assert not {skill for page, skill, *_ in given if page == "Rum Deal"} - {
        *("Farming", "Fishing", "Prayer"),
    }
    points = {row["page_name"]: row["quest_points"] for row in tables["quest_rewards"]}
    assert (points["Rum Deal"], points["Troll Stronghold"]) == (2, 1)


# ------------------------------------------------------------------------------------- regions


def person(**about: Any) -> Account:
    quests = {
        str(n): {"quest_id": n, "title": title, "status": status, "eligible": True, "qp": 1}
        for n, (title, status) in enumerate(about.pop("quests", {}).items())
    }
    values = {"id": "a", "rsn": "A", "account_mode": "ironman", "is_members": True}
    return Account.model_validate({**values, "created_at": "", "quests": quests, **about})


def place(name: str, parent: str | None = None, *, league: str | None = None) -> Row:
    return {
        "page_name": name,
        "location": f"[[{parent}]]" if parent else None,
        **({"league_region": league} if league else {}),
    }


def fill_places(knowledge: Database, *places: Row, gates: list[RegionGate] | None = None) -> None:
    with knowledge.write() as conn:
        replace_catalogue(conn, "locations", read("locations", infobox_location=list(places)))
        if gates is not None:
            publish_curated(conn, [], [], gates)


def gate(region: str, *quests: str, **about: Any) -> RegionGate:
    return RegionGate(region=region, quests=list(quests), members=True, reason="-", **about)


def test_a_gate_holds_for_whatever_is_inside(knowledge: Database) -> None:
    fill_places(
        knowledge,
        place("Bakery", "Market"),
        place("Market", "City"),
        place("City", "Land"),
        place("Land"),
        place("Free town", "City"),
        gates=[gate("City", "City quest"), gate("Land", "Land quest"), gate("Free town")],
    )
    with knowledge.read() as conn:
        regions = Regions(conn)
        nearest = regions.access(person(quests={"City quest": "NOT_STARTED"}), "Bakery")
        assert [r.quest for r in nearest.requirements] == ["City quest"]
        assert nearest.requirements[0].status is Status.UNMET
        assert regions.access(person(), "Free town").requirements == []
        assert regions.access(person(), "Nowhere on record").requirements == []
        (members, *_) = regions.access(person(is_members=False), "Bakery").requirements
        assert members.status is Status.UNMET


def test_places_in_each_other_end_somewhere(knowledge: Database) -> None:
    chain = [place(f"P{n}", f"P{n + 1}") for n in range(MAX_DEPTH * 2)]
    fill_places(knowledge, place("A", "B"), place("B", "C"), place("C", "A"), *chain, gates=[])
    with knowledge.read() as conn:
        regions = Regions(conn)
        assert [row["page_name"] for row in regions.around("A")] == ["A", "B", "C"]
        assert regions.gate("A") is None
        assert not regions.is_wilderness("A")
        assert len(list(regions.around("P0"))) == MAX_DEPTH


def test_an_unfinished_quest_leaves_it_open(knowledge: Database) -> None:
    fill_places(knowledge, *DATA["buckets"]["infobox_location"])
    with knowledge.write() as conn:
        publish_curated(conn, [], [], read_region_gates(REPO_ROOT / "docs" / "region_gates.yaml"))
    expected = {
        "NOT_STARTED": (Status.UNMET, []),
        "STARTED": (
            Status.UNKNOWN,
            ["Accessible once bridge is repaired during Secrets of Amberfell"],
        ),
        "COMPLETED": (Status.MET, []),
    }
    with knowledge.read() as conn:
        for progress, (status, notes) in expected.items():
            access = Regions(conn).access(person(quests={AMBERFELL: progress}), "Amberfell")
            assert [r.status for r in access.requirements if r.quest] == [status]
            assert access.notes == notes
        never_synced = Regions(conn).access(person(quests={}), "Amberfell")
        assert [r.status for r in never_synced.requirements if r.quest] == [Status.UNKNOWN]


def test_the_curated_gates_are_sound() -> None:
    gates = {gate.region: gate for gate in read_region_gates(REPO_ROOT / "docs/region_gates.yaml")}
    assert gates["Amberfell"].quests == [AMBERFELL]
    assert gates["Prifddinas"].quests == ["Plague's End"]
    # All of these are open to any member; what was true of them years ago no longer is.
    for region in ("Morytania", "Keldagrim"):
        assert (gates[region].quests, gates[region].members) == ([], True)
    with pytest.raises(ValueError, match="no quest"):
        RegionGate(region="X", partial=True, members=True, reason="")


# ------------------------------------------------------------------------------ the old database


def test_a_filled_database_from_before_gets_the_tables(tmp_path: Path) -> None:
    path = tmp_path / "older.db"
    known = migrations.load_migrations("knowledge")
    with pytest.MonkeyPatch.context() as patch:
        older = [m for m in known if m.version <= 6]
        patch.setattr("rs3_workbench.db.connection.load_migrations", lambda _name: older)
        db = open_knowledge(path)
        with db.write() as conn:
            for name in ("storeline", "infobox_quest"):
                replace_bucket(conn, name, DATA["buckets"][name])
            replace_bucket(conn, "infobox_item", ITEMS)
        with db.read() as conn:
            before = _counts(conn, "items", "store_lines", "quests")
            with pytest.raises(sqlite3.OperationalError):
                _counts(conn, "item_spawns")
        db.close()
    for _ in range(2):  # and once more, which changes nothing
        db = open_knowledge(path)
        load_curated(db, REPO_ROOT / "docs")
        with db.read() as conn:
            assert _counts(conn, "items", "store_lines", "quests") == before
            assert min(before) > 0
            assert _counts(conn, *DOWNLOADS.values())[-len(CATALOGUES) :] == [0] * len(CATALOGUES)
            assert _counts(conn, "region_gates")[0] > 20
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        db.close()


def _counts(conn: sqlite3.Connection, *tables: str) -> list[int]:
    return [conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in tables]


# --------------------------------------------------------------------------------------- syncing


@pytest.fixture
def wiki(wiki: FakeWiki, upstream: FakeUpstream) -> FakeWiki:
    wiki.buckets = {name: [] for name in BUCKETS} | DATA["buckets"] | {"infobox_item": ITEMS}
    wiki.pages = {title: (1, text) for title, text in DATA["pages"].items()}
    upstream.handlers["runescape.wiki"] = wiki.answer
    return wiki


def download(client: Client, *names: str) -> dict[str, Any]:
    client.post("/sync/buckets", 202, buckets=list(names))
    deadline = time.monotonic() + 10
    while (status := client.get("/sync/status"))["running"]:
        assert time.monotonic() < deadline, "the download never ended"
        time.sleep(0.01)
    return status


@pytest.fixture
def synced(boot: Callable[..., Client], wiki: FakeWiki, model: ScriptedModel) -> Client:
    client = boot(llm=model)
    client.post("/llm/profiles/env/default")
    assert download(client)["last_sync"]["status"] != "failed"
    return client


def test_one_download_gets_everything(boot: Callable[..., Client], wiki: FakeWiki) -> None:
    client = boot()
    before = client.get("/sync/status")["buckets"]
    assert before.keys() == DOWNLOADS.keys() >= CATALOGUES.keys()
    assert {bucket["coverage"] for bucket in before.values()} == {"missing"}
    buckets = download(client)["buckets"]
    assert {bucket["coverage"] for bucket in buckets.values()} == {"full"}
    rows = {name: buckets[name]["rows"] for name in CATALOGUES}
    assert rows == {
        "item_spawns": 1 + DATA["pages"]["Rope"].count("{{ItemSpawnLine"),
        "farming_crops": 1,
        "shops": 3,
        "locations": 4,
        "resource_nodes": len(read("resource_nodes")["resource_nodes"]),
        "quest_rewards": 7,
    }


def test_an_older_installation_only_lacks_what_is_new(
    boot: Callable[..., Client], wiki: FakeWiki
) -> None:
    client = boot()
    known = [name for name in DOWNLOADS if name not in CATALOGUES]
    buckets = download(client, *known)["buckets"]
    assert {n for n, b in buckets.items() if b["coverage"] == "missing"} == CATALOGUES.keys()
    wiki.queries.clear()
    buckets = download(client, *CATALOGUES)["buckets"]
    assert {bucket["coverage"] for bucket in buckets.values()} == {"full"}
    assert wiki.count("infobox_item") == 0
    client.post("/sync/buckets", 422, buckets=["no_such_catalogue"])


async def test_a_failed_catalogue_leaves_the_last_one(sync: WikiSync, wiki: FakeWiki) -> None:
    await sync.sync_buckets(["item_spawns", "shops"])
    before = sync.status().buckets
    wiki.pages["Dwellberries"] = (2, "Nothing lies around any more")
    wiki.fail_when = "infobox_shop"
    report = await sync.sync_buckets(["item_spawns", "shops"])
    assert report.status == "failed"
    after = sync.status().buckets
    assert after["shops"] == before["shops"]
    assert after["shops"].rows == 3


async def test_changes_on_the_wiki_reach_the_catalogues(sync: WikiSync, wiki: FakeWiki) -> None:
    await sync.sync_buckets(list(DOWNLOADS))
    rows = sync.status().buckets["item_spawns"].rows

    wiki.queries.clear()
    wiki.change(1, "Somewhere else")
    assert (await sync.run_incremental()).status != "failed"
    assert wiki.count("Dwellberries") == 0  # none of the pages were read again

    line = "{{ItemSpawnLine|name=Rope|location=[[Varrock]]|1,2|text=Here}}"
    wiki.pages["Rope"] = (2, DATA["pages"]["Rope"] + line)
    wiki.change(2, "Rope")
    assert (await sync.run_incremental()).status != "failed"
    status = sync.status().buckets["item_spawns"]
    assert (status.rows, status.coverage, status.is_stale) == (rows + 1, "full", False)


# ---------------------------------------------------------------------------------- Dwellberries


@pytest.fixture
def iron(synced: Client, upstream: FakeUpstream) -> Client:
    return play(synced, upstream)


def play(
    client: Client, upstream: FakeUpstream, mode: str = "ironman", rsn: str = "Zed", **quests: str
) -> Client:
    skills = {"farming": 20, "hunter": 19, "mining": 60}
    payload = player_payload(skills, {**QUESTS, **quests})
    serve_players(upstream, {rsn: payload})
    player = client.add_account(rsn, mode)
    player.post(f"/accounts/{player.account_id}/sync")
    teleports = read_teleports(REPO_ROOT / "docs" / "teleports.yaml")
    assert "lodestone:seers-village" in str(teleports)
    path = f"/accounts/{player.account_id}/unlocks"
    player.http.put(f"/api{path}", json={"lodestone:seers-village": True}).raise_for_status()
    return player


def sources(player: Client, item: str) -> dict[str, Any]:
    root = player.get("/items/acquisition", item=item)["root"]
    assert all(route["status"] != "unmet" for route in root["routes"])
    assert all(route["status"] == "unmet" for route in root["blocked_routes"])
    return root


@pytest.mark.parametrize("mode", ["ironman", "group_ironman", "hardcore_ironman"])
def test_dwellberries(synced: Client, upstream: FakeUpstream, wiki: FakeWiki, mode: str) -> None:
    player = play(synced, upstream, mode)
    wiki.queries.clear()
    root = sources(player, "Dwellberries")
    assert wiki.queries == []  # it all comes from what has been downloaded

    spawn, *shops, zombie = root["routes"]
    assert (zombie["method"], zombie["drop_kind"]) == ("drop", "combat")
    assert (spawn["method"], spawn["status"], spawn["spawn_count"]) == ("spawn", "met", 5)
    assert "McGrubor's Wood" in spawn["title"]
    assert spawn["requirements"] == []
    assert (spawn["coords"]["x"], spawn["coords"]["y"]) == (2633, 3496)
    assert (spawn["nearest_travel"]["name"], spawn["nearest_travel"]["status"]) == (SEERS, "met")
    assert spawn["nearest_travel"]["distance_tiles"] < 100
    assert spawn["nearest_travel"]["place"] == "McGrubor's Wood"

    assert [shop["title"] for shop in shops] == [
        "Funch's Fine Groceries, Grand Tree",
        "Grand Tree Groceries, Grand Tree",
    ]
    for shop in shops:
        assert (shop["method"], shop["status"], shop["unit_cost"]) == ("shop", "met", 4)
        assert shop["nearest_travel"]["name"] == "Spirit tree – Tree Gnome Stronghold"
        assert shop["nearest_travel"]["status"] == "met"

    locked = {route["method"]: route for route in root["blocked_routes"]}
    # The wiki also has them as a drop of the bush, which is what growing them already says.
    assert (locked.keys(), len(root["blocked_routes"])) == ({"gather", "shop"}, 2)
    grow = locked["gather"]
    assert grow["title"] == "Grow Dwellberries (Farming)"
    assert (grow["facility"], grow["inputs"][0]["item"]) == ("Bush patch", "Dwellberry seed")
    assert grow["blocked_by"] == ["36 Farming (you have 20)"]
    assert locked["shop"]["title"] == "Fern's Finds, Amberfell"
    assert AMBERFELL in locked["shop"]["blocked_by"][0]


def test_amberfell_opens_along_the_way(synced: Client, upstream: FakeUpstream) -> None:
    for rsn, progress, status in (("One", "STARTED", "unknown"), ("Two", "COMPLETED", "met")):
        player = play(synced, upstream, rsn=rsn, **{AMBERFELL: progress})
        (ferns,) = (r for r in sources(player, "Dwellberries")["routes"] if "Fern's" in r["title"])
        assert ferns["status"] == status
        told = "Accessible once bridge is repaired during Secrets of Amberfell" in ferns["notes"]
        assert told is (progress == "STARTED")


def test_main_accounts_buy_first(synced: Client, upstream: FakeUpstream) -> None:
    serve_prices(upstream, {2126: {"high": 900, "low": 800}})
    routes = sources(play(synced, upstream, "main"), "Dwellberries")["routes"]
    assert [route["method"] for route in routes] == ["ge", "spawn", "shop", "shop", "drop"]


def test_mines_that_can_be_got_to_are_added(iron: Client) -> None:
    (mine,) = (r for r in sources(iron, "Adamantite ore")["routes"] if r["method"] == "gather")
    assert mine["status"] == "met"
    # Those kept by hand come first. Of the wiki's, only what this character can get to is added.
    assert {"Rimmington mine", "Grand Tree mine"} <= {*mine["locations"]}
    assert "Trahaearn adamantite mine" not in mine["locations"]


def test_ingredients_have_spawns_too_but_no_way_there(iron: Client) -> None:
    routes = sources(iron, "Rope")["routes"]
    assert {route["method"] for route in routes} == {"spawn"}
    assert routes[0]["title"] == "Pick up in Karamja (1 spawn)"
    # The quest isn't on this character's list, so whether it is done is unknown.
    assert {r["status"] for r in routes if "Fishing Platform" in r["title"]} == {"unknown"}


# ------------------------------------------------------------------------------- what the AI sees


def told(player: Client, model: ScriptedModel, tool: str, **args: Any) -> str:
    model.turns.clear()
    model.calls((tool, args))
    model.says("See the card.")
    assert player.post("/ask", question="And?")["error"] is None
    (result,) = model.tool_results()
    return result


def test_the_ai_is_told_of_every_way(iron: Client, model: ScriptedModel) -> None:
    facts = told(iron, model, "get_item_sources", item="Dwellberries").splitlines()
    first = next(line for line in facts if line.startswith("- "))
    assert first.startswith(f"- Pick up in McGrubor's Wood (5 spawns) — free, nearest: {SEERS} (")
    (shop,) = (line for line in facts if "Funch's Fine Groceries" in line)
    assert "4 gp" in shop
    assert "nearest: Spirit tree – Tree Gnome Stronghold" in shop
    assert "- Grow Dwellberries (Farming): blocked — needs 36 Farming (you have 20)" in facts
    assert any(
        line.startswith(f"- Fern's Finds, Amberfell: blocked — needs {AMBERFELL}") for line in facts
    )


@pytest.mark.parametrize(
    ("answer", "is_kept"),
    [
        ("Pick up one of the 5 free spawns in McGrubor's Wood [E1].", True),
        ("There are 5 spawns, and a shop sells them for 4 gp [E1].", True),
        ("Growing them needs 36 Farming, and you have 20 [E1].", True),
        ("There are 6 free spawns in McGrubor's Wood [E1].", False),
        ("Growing them needs 30 Farming [E1].", False),
    ],
)
def test_what_the_ai_says_of_it_is_checked(
    iron: Client, model: ScriptedModel, answer: str, is_kept: bool
) -> None:
    model.calls(("get_item_sources", {"item": "Dwellberries"}))
    model.says(answer)
    assert (answer in iron.post("/ask", question="Where?")["text"]) is is_kept


@pytest.fixture
def quester(synced: Client, upstream: FakeUpstream) -> Client:
    player = play(
        synced,
        upstream,
        **{
            "Rum Deal": "STARTED",
            "My Arm's Big Adventure": "NOT_STARTED",
            "Back to my Roots": "NOT_STARTED",
            "Enlightened Journey": "COMPLETED",
            "Dream Mentor": "NOT_STARTED",
        },
    )
    return player


def test_quests_for_a_skill(quester: Client, model: ScriptedModel) -> None:
    result = told(quester, model, "get_quest_xp_rewards", skill="farming")
    facts = [line.removeprefix("- ") for line in result.splitlines() if line.startswith("- ")]
    # What can be done now goes before what gives more.
    assert facts[:4] == [
        "This character has 20 Farming",
        "Rum Deal: 7,000 Farming XP (lamp); already started, can go on now",
        "Back to my Roots: 24,000 Farming XP; can't start yet:"
        " Missing prerequisite quests or skills",
        "My Arm's Big Adventure: 5,000 Farming XP; can't start yet:"
        " Missing prerequisite quests or skills",
    ]
    assert "Enlightened Journey" not in result
    assert (
        "Any skill, so Farming too: Troll Stronghold: 10,000 XP (lamp; wiki: Two mysterious lamps"
        in result
    )

    everything = told(
        quester, model, "get_quest_xp_rewards", skill="Farming", include_completed=True
    )
    assert "Enlightened Journey: 3,000 Farming XP; already completed" in everything
    one = told(quester, model, "get_quest_xp_rewards", skill="Farming", limit=1)
    assert "Rum Deal" in one
    assert "Back to my Roots" not in one
    assert "There are more quests with Farming XP than are listed here" in one


def test_combat_lamps_count_for_the_skills_they_name(quester: Client, model: ScriptedModel) -> None:
    ranged = told(quester, model, "get_quest_xp_rewards", skill="range")
    assert "Dream Mentor: 15,000 XP (lamp; wiki: " in ranged
    assert "Dream Mentor" not in told(quester, model, "get_quest_xp_rewards", skill="Prayer")
    magic = told(quester, model, "get_quest_xp_rewards", skill="Magic")
    assert "Dream Mentor: 15,000 XP (lamp; wiki: " in magic
    assert " + 10,000 Magic XP; " in magic


def test_no_such_skill(quester: Client, model: ScriptedModel) -> None:
    assert "'Sailing' isn't a skill" in told(
        quester, model, "get_quest_xp_rewards", skill="Sailing"
    )
    assert "Invalid arguments: limit" in told(
        quester, model, "get_quest_xp_rewards", skill="Magic", limit=0
    )


def test_rewards_that_were_never_downloaded(player: Client, model: ScriptedModel) -> None:
    result = told(player, model, "get_quest_xp_rewards", skill="Farming")
    assert "Quest rewards aren't downloaded yet" in result
    assert "is known to give" not in result


@pytest.mark.parametrize(
    ("answer", "is_kept"),
    [
        ("Rum Deal gives 7,000 Farming experience [E1].", True),
        ("Rum Deal gives 7,000 XP in Farming [E1].", True),
        ("Rum Deal gives 9,000 Farming XP [E1].", False),
        ("Rum Deal gives 7,000 gp [E1].", False),
    ],
)
def test_experience_is_experience_however_it_is_called(
    quester: Client, model: ScriptedModel, answer: str, is_kept: bool
) -> None:
    model.calls(("get_quest_xp_rewards", {"skill": "Farming"}))
    model.says(answer)
    assert (answer in quester.post("/ask", question="Quests?")["text"]) is is_kept


# -------------------------------------------------------------------------------- the Wilderness


REAL_GATES = REPO_ROOT / "docs" / "region_gates.yaml"


def publish(knowledge: Database, **rows: list[Row]) -> None:
    """Add these to the catalogues, each by its table."""
    with knowledge.write() as conn:
        for table, added in rows.items():
            for row in added:
                marks = ", ".join("?" * len(row))
                conn.execute(
                    f"INSERT INTO {table} ({', '.join(row)}) VALUES ({marks})", tuple(row.values())
                )


def knowledge_of(client: Client) -> Database:
    return client.http.app.state.services.knowledge  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("page", "league", "is_wild"),
    [
        ("Western Ruins", "Wilderness", True),  # leads to "Ruins (west)", which is what is known
        ("Western Ruins", None, True),
        ("Eastern Ruins", None, True),
        ("Wilderness volcano", None, True),
        ("Ruins (west)", None, True),
        ("Lava Maze", None, True),  # by what it is a part of
        ("Abyss", None, True),  # by its own region
        ("Nowhere on record", "Wilderness", True),
        ("Edgeville Dungeon", "Wilderness", True),  # the north of it
        ("Edgeville Dungeon", None, False),
        ("Edgeville", "Misthalin", False),
        ("Daemonheim", "Wilderness", False),
        ("Novite Mine", "Wilderness", False),  # it is in Daemonheim
        ("Fort Forinthry", "Misthalin", False),
        ("Dwarven Mine resource dungeon", "Asgarnia&Wilderness", False),
        ("Varrock", None, False),
        (None, None, False),
    ],
)
def test_the_wilderness_is_known_by_any_name(
    knowledge: Database, page: str | None, league: str | None, is_wild: bool
) -> None:
    fill_places(
        knowledge,
        place("Wilderness", league="Wilderness"),
        place("Ruins (west)", "Wilderness", league="Wilderness"),
        place("Lava Maze", "Wilderness"),
        place("Abyss", league="Wilderness"),
        place("Edgeville", "Misthalin", league="Misthalin"),
        place("Edgeville Dungeon", "Edgeville", league="Misthalin, Wilderness"),
        place("Daemonheim", "Wilderness", league="Wilderness"),
        place("Novite Mine", "Daemonheim", league="Wilderness"),
        place("Fort Forinthry", "Wilderness", league="Misthalin"),
        gates=read_region_gates(REAL_GATES),
    )
    with knowledge.read() as conn:
        assert Regions(conn).is_wilderness(page, league) is is_wild


def test_hardcore_accounts_are_sent_to_safe_spawns(
    synced: Client, upstream: FakeUpstream, wiki: FakeWiki
) -> None:
    def line(place: str, league: str, count: int, more: str = "") -> str:
        pins = "|".join(f"{3000 + n},3500" for n in range(count))
        return f"{{{{ItemSpawnLine|location=[[{place}]]|leagueRegion={league}|{pins}{more}}}}}"

    ruins = line("Western Ruins", "Wilderness", 9)
    unsure = line("Rellekka", "Fremennik", 1, "|requirements={{QuestIcon|Some quest}}")
    dungeon = line("Daemonheim", "Wilderness", 2)
    wiki.pages["Rope"] = (2, ruins + unsure + line("Barbarian Outpost", "Kandarin", 4) + dungeon)
    assert download(synced, "item_spawns")["last_sync"]["status"] == "ok"

    routes = sources(play(synced, upstream, "hardcore_ironman"), "Rope")["routes"]
    assert [(r["locations"][0], r["risk"]["level"], r["risk"]["warn"]) for r in routes] == [
        ("Barbarian Outpost", "none_known", False),
        ("Daemonheim", "none_known", False),
        ("Rellekka", "none_known", False),  # not certain, but nobody dies there
        ("Western Ruins", "dangerous", True),
    ]
    assert routes[-1]["risk"]["reasons"] == ["In the Wilderness"]


def test_shops_in_the_wilderness_are_dangerous(iron: Client, upstream: FakeUpstream) -> None:
    with knowledge_of(iron).write() as conn:
        conn.execute(
            "UPDATE shops SET league_region = 'Wilderness', location_page = 'Mage Arena',"
            " location_text = 'Mage Arena' WHERE page_name = 'Grand Tree Groceries'"
        )
        conn.execute("UPDATE store_lines SET store_location = '' WHERE page_name LIKE 'Grand T%'")
    hardcore = play(iron, upstream, "hardcore_ironman", rsn="Hard")
    shops = {r["title"]: r["risk"] for r in sources(hardcore, "Dwellberries")["routes"]}
    assert shops["Grand Tree Groceries, Mage Arena"]["warn"] is True
    assert shops["Funch's Fine Groceries, Grand Tree"]["warn"] is False


def test_mines_in_the_wilderness_are_never_among_safe_ones(
    synced: Client, upstream: FakeUpstream
) -> None:
    def rock(item: str, site: str, league: str) -> Row:
        page = f"{item.removesuffix(' ore')} rock"
        about = {"source_page": page, "item_name": item, "item_key": normalise_name(item)}
        where = {"location": site, "location_page": site, "is_inside": 1, "league_region": league}
        return {**about, **where, "skill": "Mining", "level": 60, "map_id": 28, "plane": 0}

    publish(
        knowledge_of(synced),
        resource_nodes=[
            rock("Drakolith", "Wilderness (level 14) volcano mine", "Wilderness"),
            rock("Drakolith", "Anachronia north-east mine", "Anachronia"),
            rock("Necrite ore", "Wilderness (level 35) hobgoblin mine", "Wilderness"),
            rock("Test ore", "Unheard-of mine", "Wilderness"),
            rock("Test ore", "Other mine", "Asgarnia"),
        ],
    )
    hardcore = play(synced, upstream, "hardcore_ironman")
    for item, wild in {
        "Drakolith": ["Wilderness (level 14) volcano mine"],
        # Kept by hand under another name, among safe ones.
        "Necrite ore": ["Wilderness hobgoblin mine (level 35)"],
        "Test ore": ["Unheard-of mine"],
    }.items():
        root = sources(hardcore, item)
        mines = [r for r in root["routes"] + root["blocked_routes"] if r["method"] == "gather"]
        safe, dangerous = sorted(mines, key=lambda route: route["risk"]["warn"])
        assert (safe["risk"]["level"], safe["risk"]["warn"]) == ("none_known", False)
        assert safe["locations"]
        assert not [name for name in safe["locations"] if "Wilderness" in name or name in wild]
        assert (dangerous["risk"]["level"], dangerous["risk"]["warn"]) == ("dangerous", True)
        assert dangerous["locations"] == wild
        assert dangerous["title"].endswith(" in the Wilderness")


# ------------------------------------------------------------------------------ broken downloads


SEED = DATA["buckets"]["infobox_seed"][0]
BROKEN = [
    ("farming_crops", "infobox_seed", [{"page_name": "Dwellberry seed", "crop_json": "["}]),
    ("farming_crops", "infobox_seed", [SEED, {"page_name": "Other seed", "crop_json": "{}"}]),
    ("farming_crops", "infobox_seed", [{**SEED, "crop_json": '[{"name":"None"}]'}]),
    ("farming_crops", "infobox_seed", []),
    ("shops", "infobox_shop", []),
    ("shops", "infobox_shop", DATA["buckets"]["infobox_shop"][:1]),
    ("shops", "infobox_shop", [{"page_name": f"Shop {n}"} for n in range(3)]),
    ("locations", "infobox_location", []),
    ("locations", "infobox_location", [{"page_name": f"Place {n}"} for n in range(9)]),
    ("resource_nodes", "infobox_ore", []),
    ("resource_nodes", "infobox_ore", [{"page_name": "Adamantite rock", "level": 40}]),
    ("resource_nodes", "infobox_mine_location", []),
    ("resource_nodes", "resource_locations", []),
    ("resource_nodes", "fishingspotlocline", [{"page_name": "X", "json": "null"}]),
    ("quest_rewards", "quest_rewards", []),
    ("quest_rewards", "quest_rewards", [{"page_name": "Rum Deal"}]),
    ("quest_rewards", "quest_rewards", [{"page_name": f"Quest {n}"} for n in range(9)]),
]


def contents(knowledge: Database, name: str) -> list[list[tuple[Any, ...]]]:
    with knowledge.read() as conn:
        tables = CATALOGUES[name].tables
        return [[tuple(row) for row in conn.execute(f"SELECT * FROM {table}")] for table in tables]


@pytest.mark.parametrize(("name", "bucket", "rows"), BROKEN)
async def test_a_broken_answer_never_replaces_a_catalogue(
    sync: WikiSync, wiki: FakeWiki, knowledge: Database, name: str, bucket: str, rows: list[Row]
) -> None:
    await sync.sync_buckets([name])
    before, status = contents(knowledge, name), sync.status()
    assert all(before)
    good, wiki.buckets[bucket] = wiki.buckets[bucket], rows

    report = await sync.sync_buckets([name])
    assert (report.status, report.bucket_rows) == ("failed", {})
    assert report.error
    assert contents(knowledge, name) == before
    assert sync.status().buckets == status.buckets

    # The same when it is only read again because something else has changed.
    wiki.change(1, "A different page")
    report = await sync.run_incremental()
    assert (report.status, report.bucket_rows) == ("failed", {})
    assert contents(knowledge, name) == before
    assert sync.status().watermark == status.watermark
    with knowledge.read() as conn:
        assert _counts(conn, "sync_seen_changes") == [0]

    # So that it is tried again.
    wiki.buckets[bucket] = good
    report = await sync.run_incremental()
    assert (report.status, report.changes_seen) == ("ok", 1)
    assert name in report.bucket_rows
    with knowledge.read() as conn:
        assert _counts(conn, "sync_seen_changes") == [1]


@pytest.mark.parametrize("name", list(CATALOGUES))
async def test_a_first_download_of_nothing_is_no_catalogue(
    sync: WikiSync, wiki: FakeWiki, name: str
) -> None:
    wiki.buckets = {bucket: [] for bucket in BUCKETS}
    wiki.pages = {}
    assert (await sync.sync_buckets([name])).status == "failed"
    assert sync.status().buckets[name].coverage == "missing"


async def test_spawns_that_all_disappear_are_kept(sync: WikiSync, wiki: FakeWiki) -> None:
    await sync.sync_buckets(["item_spawns"])
    before = sync.status().buckets["item_spawns"]
    for pages in ({}, {title: (2, "{{ItemSpawnLine}}") for title in wiki.pages}):
        wiki.pages = pages
        wiki.change(len(pages) + 1, "Rope")
        assert (await sync.sync_buckets(["item_spawns"])).status == "failed"
        assert (await sync.run_incremental()).status == "failed"
        assert sync.status().buckets["item_spawns"] == before


async def test_losing_most_of_one_skill_or_of_what_it_takes_is_noticed(
    sync: WikiSync, wiki: FakeWiki, knowledge: Database
) -> None:
    mines = wiki.buckets["infobox_mine_location"]
    needs = [row for row in wiki.buckets["resource_locations"] if row["requirements"] != "None"]
    await sync.sync_buckets(["resource_nodes"])
    before = contents(knowledge, "resource_nodes")
    for changed in (
        {"infobox_mine_location": mines[:1]},
        {"resource_locations": [{**row, "requirements": None} for row in needs]},
    ):
        good, wiki.buckets = wiki.buckets, wiki.buckets | changed
        report = await sync.sync_buckets(["resource_nodes"])
        wiki.buckets = good
        assert ("rows of Mining" if "infobox_mine_location" in changed else "requirements") in (
            report.error or ""
        )
        assert contents(knowledge, "resource_nodes") == before


# ------------------------------------------------------------------------------ pins and numbers


@pytest.mark.parametrize("x", ["9" * 8, "9" * 24, "9" * 320, "6400", "-5", "nan", "inf"])
async def test_a_pin_off_the_map_is_left_out(
    sync: WikiSync, wiki: FakeWiki, knowledge: Database, x: str
) -> None:
    text = f"{{{{ItemSpawnLine|location=[[Varrock]]|{x},3496}}}}"
    (row,) = spawns_of(text)
    assert (row["x"], row["y"], row["coords_json"], row["spawn_count"]) == (None, None, "[]", 1)
    (row,) = spawns_of(text.replace("}}", "|3200,3400}}"))
    assert (row["x"], row["y"], row["coords_json"]) == (3200, 3400, "[[3200,3400]]")

    mines = [
        {**row, "map_args": json.dumps({"1": f"x:{x},y:3331", "mapID": "28"})}
        for row in DATA["buckets"]["infobox_mine_location"]
    ]
    nodes = read("resource_nodes", infobox_mine_location=mines)["resource_nodes"]
    assert {(n["x"], n["y"]) for n in nodes if n["skill"] == "Mining"} == {(None, None)}

    wiki.pages["Dwellberries"] = (2, text)
    assert (await sync.sync_buckets(["item_spawns"])).status == "ok"


@pytest.mark.parametrize(
    ("pin", "spot"),
    [
        ("objectid:113203,x:1177,y:4188", (1177, 4188)),
        ("x:1177,y:4188,plane:0", (1177, 4188)),
        ("x:106, y:150\n", (106, 150)),
        ("4460, 3395", (4460, 3395)),
        ("objectid:113203,x:1177,y:1e400", (None, None)),
        ("objectid:113203,x:1177,y:1e3", (None, None)),
        ("x:1177,y:4188abc", (None, None)),
        ("x:1177,y:4188.5.1", (None, None)),
        ("x:1e3,y:4188", (None, None)),
        ("max:1177,y:4188", (None, None)),
        ("4460, 3e3", (None, None)),
    ],
)
def test_a_pin_is_all_of_its_fields(pin: str, spot: tuple[int | None, int | None]) -> None:
    assert _first_pin({"1": pin}) == spot
    # What can't be read doesn't hide the next one.
    assert _first_pin({"1": pin, "2": "x:5,y:6"}) == (spot if spot[0] else (5, 6))


def test_without_a_pin_the_place_leads_there(iron: Client, wiki: FakeWiki) -> None:
    wiki.pages["Dwellberries"] = (2, "{{ItemSpawnLine|location=[[Varrock]]|99999999,3496}}")
    download(iron, "item_spawns")
    for x in (None, 99_999_999, float("inf")):  # the last two from before they were refused
        with knowledge_of(iron).write() as conn:
            conn.execute("UPDATE item_spawns SET x = ?, y = 3496 WHERE location = 'Varrock'", (x,))
        spawn = sources(iron, "Dwellberries")["routes"][0]
        assert (spawn["title"], spawn["coords"]) == ("Pick up in Varrock (1 spawn)", None)
        assert spawn["nearest_travel"]["destination"] == "Grand Exchange"
        assert spawn["nearest_travel"]["distance_tiles"] is None


def test_the_grid_is_what_the_maps_say() -> None:
    maps = json.loads((REPO_ROOT / "docs" / "maps.json").read_text("utf-8"))
    (west, south), (east, north) = maps[str(WORLD)]["bounds"]
    assert (west, south, east, north) == GRID


async def test_what_does_not_fit_in_the_database_is_a_failed_sync(
    sync: WikiSync, wiki: FakeWiki, monkeypatch: pytest.MonkeyPatch
) -> None:
    await sync.sync_buckets(["farming_crops"])
    before = sync.status().buckets["farming_crops"]
    (crop,) = read("farming_crops")["farming_crops"]

    async def fetch(*_: Any) -> dict[str, list[Row]]:
        return {"farming_crops": [{**crop, "level": 10**24}]}

    monkeypatch.setattr(CatalogueClient, "fetch", fetch)
    wiki.change(1, "A different page")
    for report in (await sync.sync_buckets(["farming_crops"]), await sync.run_incremental()):
        assert (report.status, report.error) == ("failed", NOT_SAVED)
        last = sync.status().last_sync
        assert last
        assert last.status == "failed"
    assert sync.status().buckets["farming_crops"] == before
    monkeypatch.undo()
    seeds = [{**SEED, "level": "9" * 24}]
    assert read("farming_crops", infobox_seed=seeds)["farming_crops"][0]["level"] is None


# ----------------------------------------------------------------------------- mines with parts


DONDAKAN = "Dondakan's mine"


def quest_icon(title: str) -> str:
    return f"[[File:{title} icon.png|link={title}|x25px]]&nbsp;[[{title}|{title}]]"


def test_a_part_of_a_mine_takes_what_the_mine_does() -> None:
    quest = quest_icon("Between a Rock...")
    rows = read(
        "resource_nodes",
        infobox_mine_location=[
            {"page_name": "Adamantite rock", "site": site}
            for site in (
                *(f"{DONDAKAN}#During quest", f"{DONDAKAN}#After quest", DONDAKAN),
                *("Deep mine", "Deep mine (Some quest)", "Old Ruins mine", "Cave mine"),
            )
        ],
        resource_locations=[
            {"page_name": DONDAKAN, "location": DONDAKAN, "requirements": f"{quest} (partial)"},
            {"page_name": DONDAKAN, "location": DONDAKAN, "requirements": f"{quest}\n* [[Helmet]]"},
            {"page_name": "Deep mine", "location": "Deep mine", "requirements": quest_icon("One")},
            {
                "page_name": "Deep mine (Some quest)",
                "location": "Deep mine",
                "requirements": quest_icon("Two"),
            },
            {"page_name": "X", "location": "Old ruins Mine", "requirements": quest_icon("Three")},
            {"page_name": "Cave", "location": "Cave", "league_region": "Asgarnia"},
            {"page_name": "Cave", "location": "Cave", "league_region": "Wilderness"},
        ],
    )["resource_nodes"]
    mines = {row["location"]: row for row in rows if row["skill"] == "Mining"}
    for part in (" (During quest)", " (After quest)", ""):
        # Being on the quest may do, by one of the rows. Not having started it doesn't.
        quest_need, *others = json.loads(mines[DONDAKAN + part]["needs_json"])
        assert quest_need == {"kind": "quest", "name": "Between a Rock...", "stage": "partial"}
        assert [need["name"] for need in others] == ["Helmet"]
        assert mines[DONDAKAN + part]["location_page"] == DONDAKAN
    assert mines["Deep mine"]["requirements"] == "One"
    assert mines["Deep mine (Some quest)"]["requirements"] == "Two"
    assert mines["Old Ruins mine"]["requirements"] == "Three"
    assert mines["Cave mine"]["league_region"] == "Wilderness"


@pytest.mark.parametrize(
    ("progress", "status"), [("NOT_STARTED", None), ("STARTED", "unknown"), ("COMPLETED", "met")]
)
def test_nobody_is_sent_to_a_mine_behind_a_quest(
    synced: Client, upstream: FakeUpstream, wiki: FakeWiki, progress: str, status: str | None
) -> None:
    wiki.buckets["infobox_ore"] = [
        *DATA["buckets"]["infobox_ore"],
        {"page_name": "Gold rock", "level": 40, "ore": ["Gold ore"]},
    ]
    wiki.buckets["infobox_mine_location"] = [
        *DATA["buckets"]["infobox_mine_location"],
        {"page_name": "Gold rock", "site": f"{DONDAKAN}#After quest"},
    ]
    needs = quest_icon("Between a Rock...")
    wiki.buckets["resource_locations"] = [
        *DATA["buckets"]["resource_locations"],
        {"page_name": DONDAKAN, "location": DONDAKAN, "requirements": f"{needs} (partial)"},
        {"page_name": DONDAKAN, "location": DONDAKAN, "requirements": needs},
    ]
    assert download(synced, "resource_nodes")["last_sync"]["status"] == "ok"
    player = play(synced, upstream, **{"Between a Rock...": progress})
    root = sources(player, "Gold ore")
    mines = [r for r in root["routes"] if r["method"] == "gather" and "Gold rock" in r["title"]]
    assert [mine["status"] for mine in mines] == ([status] if status else [])


# ----------------------------------------------------------------- asking as little as possible


@pytest.mark.parametrize(
    "tokens",
    [["A", "B", "A"], ["A", "A"], ["A", "B", "C", "D", "B"], [""], [None], [7], [["A"]]],
)
async def test_a_list_that_goes_around_in_circles_ends(tokens: list[Any]) -> None:
    class Looping:
        asked = 0

        async def wiki(self, _: dict[str, Any]) -> dict[str, Any]:
            token = tokens[self.asked]  # an IndexError if it goes on
            self.asked += 1
            return {
                "query": {"embeddedin": [{"title": "X"}]},
                "continue": {"eicontinue": token, "continue": "-||"},
            }

    client = Looping()
    with pytest.raises(UpstreamError):
        await WikiPages(client).fetch_titles_using("ItemSpawnLine")  # type: ignore[arg-type]
    assert client.asked == len(tokens)


async def test_a_long_list_is_read_to_its_end(sync: WikiSync, wiki: FakeWiki) -> None:
    line = "{{ItemSpawnLine|location=[[Varrock]]|3200,3400}}"
    wiki.pages = {f"Item {n:02}": (1, line) for n in range(7)}
    wiki.page_size = 2
    assert (await sync.sync_buckets(["item_spawns"])).bucket_rows == {"item_spawns": 7}


def test_a_large_tree_asks_the_database_little(
    iron: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    services = iron.http.app.state.services  # type: ignore[attr-defined]
    knowledge = services.knowledge
    monsters = [f"Monster {n}" for n in range(300)]
    drops = [
        {"page_name": name, "item_name": "Rope", "drop_json": '{"Drop type":["combat"]}'}
        for name in monsters
    ]
    parts = [{"name": "Rope", "quantity": "1"}, {"name": "Dwellberries", "quantity": "1"}] * 60
    made = {"outputs": [{"name": "Root", "quantity": "1"}], "materials": parts, "skills": []}
    with knowledge.write() as conn:
        replace_bucket(conn, "dropsline", drops)
        replace_bucket(
            conn,
            "recipe",
            [
                {
                    "page_name": "Root",
                    "production_main_output": ["Root"],
                    "production_json": json.dumps(made),
                }
            ],
        )
    statements: list[str] = []
    connect = connection.connect_reader

    def traced(path: Path) -> sqlite3.Connection:
        conn = connect(path)
        if path == knowledge.path:
            conn.set_trace_callback(statements.append)
        return conn

    monkeypatch.setattr(connection, "connect_reader", traced)
    context = services.accounts.context(iron.account_id)
    resolver = AcquisitionResolver(knowledge, travel=services.travel)

    def cost(item: str) -> int:
        statements.clear()
        used = resolver.resolve(context, item).nodes_used
        assert used == (DEFAULT_MAX_NODES if item == "Root" else 1)
        for table in ("locations", "shops"):
            assert sum(f"FROM {table} " in query for query in statements) <= 1
        assert sum("FROM monsters " in query for query in statements) <= 1
        queries = Counter(query for query in statements if query.startswith("SELECT"))
        assert [query for query, times in queries.items() if times > 1] == []
        return len(statements)

    assert cost("Rope") < 60
    assert cost("Root") < 60


# ------------------------------------------------------------------------- what experience is for


def lamp(quest: str, skill: str, xp: int, about: str) -> Row:
    span = f'<span class="xpreward" data-skill="{skill}" data-xp="{xp}" data-bonus="false">'
    return {
        "page_name": quest,
        "rewards": f"* {span}{xp:,} [[File:X.png]] experience</span> {about}",
    }


FALL = (
    "used for any combat skill (including Summoning, Prayer and Slayer, but excluding Necromancy)"
)
VOID = "each in any combat skill level 75 or higher (except [[Necromancy]] and [[Constitution]])"


@pytest.mark.parametrize(
    ("kind", "note", "allowed", "refused"),
    [
        (
            "Combat",
            f"75,000 lamp {FALL} at or above 79",
            "Magic Slayer Prayer",
            "Necromancy Mining",
        ),
        (
            "Combat",
            "50,000 each in any combat skill (except Necromancy and Constitution)",
            "Magic Attack",
            "Necromancy Constitution Farming",
        ),
        ("Any", "Lamp for any skill except Invention", "Farming Magic", "Invention"),
        ("Any", "Any skill other than Slayer or Farming", "Magic Mining", "Slayer Farming"),
        ("Any", "Lamp for any skill, but not Necromancy", "Farming", "Necromancy"),
        ("Any", "Lamp for any skill (cannot be used on Invention)", "Farming", "Invention"),
        ("Any", "Lamp for any skill (Invention is excluded)", "Farming", "Invention"),
        ("Any", "Lamp for any non-elite skill", "Farming", "Invention"),
        ("Any", "Lamp for use in a free-to-play skill", "Mining Fletching", "Farming Slayer"),
        ("Any", "Lamp for any skill except combat skills", "Farming", "Attack Necromancy"),
        ("Any", "Lamp in a choice of Attack, Mining or Magic", "Attack Magic", "Farming"),
        ("Any", "Two lamps for any skill level 30 or above", "Farming Necromancy", ""),
        ("Any", "139,600 experience in total;", "", "Farming Magic"),
        ("Any", "2x 1,500 experience lamps for a total of 3,000 experience", "Farming", ""),
        ("Any", "2,500 each in any skill, up to 3 times in total", "Farming", ""),
    ],
)
def test_a_lamp_goes_where_the_wiki_says(kind: str, note: str, allowed: str, refused: str) -> None:
    amount = XpAmount(kind, 1000, "lamp" in note.casefold(), note)
    assert [skill for skill in allowed.split() if not can_go_on(amount, skill)] == []
    assert [skill for skill in refused.split() if can_go_on(amount, skill)] == []


TOME = (
    "2,500 experience each in any skill that's at least level 35, up to 3 times in total, or 1,250"
    " experience when used on an elite skill."
)


@pytest.mark.parametrize(
    ("note", "ordinary", "elite"),
    [
        (TOME, 2500, 1250),
        ("2,500 bonus experience in any non-elite skill (1,250 if elite)", 2500, 1250),
        ("2,500 experience in any skill (1,250 for elite skills)", 2500, 1250),
        ("2,500 experience in any skill. Elite skills get 1,250 experience", 2500, 1250),
        ("2,500 experience in any skill, including elite skills", 2500, 2500),
        ("2,500 experience in any skill", 2500, 2500),
        # How much that would be isn't said, or not clearly.
        ("2,500 experience in any skill (halved for elite skills)", 2500, None),
        ("2,500 experience in any skill, including elite skills at a reduced rate", 2500, None),
        ("2,500 in any skill, 1,250 on an elite skill or 625 on an elite skill", 2500, None),
        ("2,500 experience in any non-elite skill", 2500, None),
        ("2,500 experience in any skill except elite skills", 2500, None),
    ],
)
def test_elite_skills_have_their_own_rate(note: str, ordinary: int, elite: int | None) -> None:
    amount = XpAmount("Any", 2500, False, note)
    for skill, xp in (("Farming", ordinary), ("Necromancy", ordinary), ("Invention", elite)):
        found = amount_for(amount, skill)
        assert (found and found.xp) == xp, skill


@pytest.fixture
def seer(synced: Client, upstream: FakeUpstream, wiki: FakeWiki) -> Client:
    """Someone with a tome to come that gives less in Invention, and a lamp that doesn't."""
    tome, lamps = "Legacy of Seergaze", "Some Other Quest"
    wiki.buckets["quest_rewards"] = [
        *DATA["buckets"]["quest_rewards"],
        {"page_name": tome, "rewards": f"* [[Tome of xp 2nd ed]], giving {TOME}"},
        lamp(lamps, "Skill", 2000, "[[lamp]] for any skill"),
    ]
    wiki.buckets["infobox_quest"] = [
        *DATA["buckets"]["infobox_quest"],
        *({"page_name": name, "name": name} for name in (tome, lamps)),
    ]
    assert download(synced, "infobox_quest", "quest_rewards")["last_sync"]["status"] == "ok"
    return play(synced, upstream, **{tome: "STARTED", lamps: "STARTED"})


def test_the_card_has_the_rate_of_its_skill(seer: Client, model: ScriptedModel) -> None:
    invention = told(seer, model, "get_quest_xp_rewards", skill="Invention")
    assert "Any skill, so Invention too: Legacy of Seergaze: 1,250 XP (wiki: " in invention
    assert "Legacy of Seergaze: 2,500 XP" not in invention
    # By what each gives in that skill.
    assert invention.index("Some Other Quest") < invention.index("Legacy of Seergaze")
    farming = told(seer, model, "get_quest_xp_rewards", skill="Farming")
    assert "Any skill, so Farming too: Legacy of Seergaze: 2,500 XP (wiki: " in farming
    assert farming.index("Legacy of Seergaze") < farming.index("Some Other Quest")


@pytest.mark.parametrize(
    ("skill", "answer", "is_kept"),
    [
        ("Invention", "Legacy of Seergaze gives 1,250 Invention XP per use [E1].", True),
        ("Invention", "You get 1,250 XP in Invention from Legacy of Seergaze [E1].", True),
        ("Invention", "Legacy of Seergaze gives 2,500 Invention XP per use [E1].", False),
        ("Invention", "You get 2,500 XP in Invention from Legacy of Seergaze [E1].", False),
        ("Invention", "Legacy of Seergaze gives 2,500 XP per use [E1].", False),
        ("Farming", "Legacy of Seergaze gives 2,500 Farming XP per use [E1].", True),
        ("Farming", "Legacy of Seergaze gives 1,250 Farming XP per use [E1].", False),
    ],
)
def test_the_rate_for_other_skills_backs_nothing(
    seer: Client, model: ScriptedModel, skill: str, answer: str, is_kept: bool
) -> None:
    model.calls(("get_quest_xp_rewards", {"skill": skill}))
    model.says(answer)
    assert (answer in seer.post("/ask", question="Quests?")["text"]) is is_kept


def test_restricted_lamps_and_sums_are_told_apart(
    synced: Client, upstream: FakeUpstream, wiki: FakeWiki, model: ScriptedModel
) -> None:
    fall, void, disaster = "The Mighty Fall", "The Void Stares Back", "Dimension of Disaster"
    wiki.buckets["quest_rewards"] = [
        *DATA["buckets"]["quest_rewards"],
        lamp(fall, "Combat", 75000, f"[[Lamp]] {FALL} at or above level 79"),
        # However much there is to say before it.
        lamp(void, "Combat", 50000, f"[[Book|lamp]] {'so to say ' * 40}{VOID}"),
        {
            "page_name": disaster,
            "rewards": lamp("", "Skill", 139600, "in total;")["rewards"]
            + "\n*"
            + lamp("", "Farming", 4000, "[[lamp]]")["rewards"],
        },
    ]
    wiki.buckets["infobox_quest"] = [
        *DATA["buckets"]["infobox_quest"],
        *({"page_name": name, "name": name} for name in (fall, void, disaster)),
    ]
    assert download(synced, "infobox_quest", "quest_rewards")["last_sync"]["status"] == "ok"
    player = play(synced, upstream)

    def about(skill: str) -> str:
        return told(player, model, "get_quest_xp_rewards", skill=skill, limit=30)

    necromancy, magic, farming = about("Necromancy"), about("Magic"), about("Farming")
    assert fall not in necromancy
    assert void not in necromancy
    assert f"{fall}: 75,000 XP (lamp; " in magic
    assert f"{void}: 50,000 XP (lamp; " in magic
    assert f"{disaster}: 4,000 Farming XP (lamp)" in farming
    assert all("139,600" not in card for card in (necromancy, magic, farming))


def test_a_choice_is_no_reason_to_say_there_is_nothing(iron: Client, model: ScriptedModel) -> None:
    card = told(iron, model, "get_quest_xp_rewards", skill="Archaeology")
    assert "Any skill, so Archaeology too: Troll Stronghold: 10,000 XP (lamp" in card
    assert "No direct fixed Archaeology XP rewards are known" in card
    assert "is known to give" not in card


# --------------------------------------------------------------------- what the AI makes of it


@pytest.mark.parametrize(
    ("answer", "is_kept"),
    [
        ("Walk 57 tiles west from Seers' Village lodestone [E1].", True),
        ("The spawns are 57 tiles west of the Seers' Village lodestone [E1].", True),
        ("The lodestone is 57 tiles away [E1].", True),
        ("It is 57 tiles W [E1].", True),
        ("It is 57 tiles to the west [E1].", True),
        ("It's 57 tiles due west of the lodestone [E1].", True),
        ("Go west for 57 tiles [E1].", True),
        ("Walk 57 tiles east from Seers' Village lodestone [E1].", False),
        ("Walk 57 tiles north-west from Seers' Village lodestone [E1].", False),
        ("Go east for 57 tiles [E1].", False),
        ("Walk 58 tiles west from Seers' Village lodestone [E1].", False),
        ("There are 57 spawns west of the lodestone [E1].", False),
    ],
)
def test_distances_go_with_their_direction(
    quester: Client, model: ScriptedModel, answer: str, is_kept: bool
) -> None:
    model.calls(("get_item_sources", {"item": "Dwellberries"}))
    model.says(answer)
    assert (answer in quester.post("/ask", question="Where?")["text"]) is is_kept


@pytest.mark.parametrize(
    ("answer", "is_kept"),
    [
        ("Back to my Roots gives 24,000 Farming XP [E1].", True),
        ("You get 24,000 Farming XP from Back to my Roots [E1].", True),
        (
            "Rum Deal gives 7,000 Farming XP, and Back to my Roots gives 24,000 Farming XP [E1].",
            True,
        ),
        (
            "24,000 Farming XP is from Back to my Roots and 7,000 Farming XP from Rum Deal [E1].",
            True,
        ),
        ("- **Rum Deal**: 7,000 Farming XP [E1]", True),
        ("With your 20 Farming, Rum Deal gives 7,000 XP [E1].", True),
        ("Completing Rum Deal gives 7,000 XP in the Farming skill [E1].", True),
        ("Troll Stronghold gives 10,000 XP in Farming, if you choose that [E1].", True),
        ("The quest gives 7,000 Farming XP [E1].", True),
        ("Rum Deal gives 24,000 Farming XP [E1].", False),
        ("Rum Deal gives 24,000 XP [E1].", False),
        ("You get 24,000 Farming XP from Rum Deal [E1].", False),
        ("Rum Deal (24,000 Farming XP) is the best of them [E1].", False),
        ("Unlike Back to my Roots, Rum Deal gives 24,000 Farming XP [E1].", False),
        ("Back to my Roots gives 7,000 Farming XP [E1].", False),
        ("Rum Deal gives 7,000 XP in Ranged [E1].", False),
        ("Rum Deal gives 7,000 experience in the Ranged skill [E1].", False),
        ("Rum Deal gives 7,000 XP towards your Ranged level [E1].", False),
        ("Rum Deal gives 7,000 Ranged XP [E1].", False),
        ("For Ranged, Rum Deal gives 7,000 XP [E1].", False),
        ("Cook's Assistant gives 24,000 Farming XP [E1].", False),
        ("You get 24,000 Farming XP from Cook's Assistant [E1].", False),
    ],
)
def test_experience_goes_with_its_quest_and_skill(
    quester: Client, model: ScriptedModel, answer: str, is_kept: bool
) -> None:
    model.calls(("get_quest_xp_rewards", {"skill": "Farming"}))
    model.says(answer)
    assert (answer in quester.post("/ask", question="Quests?")["text"]) is is_kept


@pytest.mark.parametrize(
    ("answer", "is_kept"),
    [
        # Swan Song gives as much as Rum Deal, and Back to my Roots 24,000.
        ("Rum Deal and Swan Song each give 7,000 Farming XP [E1].", True),
        ("Both Rum Deal and Swan Song give 7,000 Farming XP [E1].", True),
        ("In Morytania, Rum Deal and Swan Song both give 7,000 Farming XP [E1].", True),
        ("You get 7,000 Farming XP each from Rum Deal and Swan Song [E1].", True),
        (
            "Rum Deal and Swan Song each give 7,000 XP, and Back to my Roots gives 24,000 XP [E1].",
            True,
        ),
        ("Rum Deal and Back to my Roots both give Farming XP: 7,000 XP and 24,000 XP [E1].", True),
        ("Rum Deal gives 7,000 XP and Back to my Roots 24,000 XP, so do both [E1].", True),
        ("Troll Stronghold gives two lamps of 10,000 XP each [E1].", True),
        ("Rum Deal and Back to my Roots each give 24,000 Farming XP [E1].", False),
        ("Rum Deal and Back to my Roots each give 7,000 Farming XP [E1].", False),
        ("Rum Deal and Back to my Roots both give 24,000 Farming XP [E1].", False),
        ("Both Rum Deal and Back to my Roots give 24,000 Farming XP [E1].", False),
        ("Rum Deal and Back to my Roots give 24,000 Farming XP each [E1].", False),
        ("Each of Rum Deal and Back to my Roots gives 24,000 Farming XP [E1].", False),
        ("You get 24,000 Farming XP each from Rum Deal and Back to my Roots [E1].", False),
        ("You get 24,000 Farming XP from both Rum Deal and Back to my Roots [E1].", False),
        ("Rum Deal, Swan Song, and Back to my Roots each give 7,000 Farming XP [E1].", False),
        ("**Rum Deal** (started) and **Back to my Roots** each give 24,000 XP [E1].", False),
        ("The Rum Deal quest and the Back to my Roots quest each give 24,000 XP [E1].", False),
        ("Rum Deal, as well as Back to my Roots, each give 24,000 Farming XP [E1].", False),
        ("Rum Deal, once done, and Back to my Roots each give 24,000 Farming XP [E1].", False),
        # Not on the card at all.
        ("Rum Deal and Cook's Assistant each give 7,000 Farming XP [E1].", False),
        ("Cook's Assistant and Rum Deal each give 7,000 Farming XP [E1].", False),
        ("Cook's Assistant, Rum Deal and Swan Song each give 7,000 Farming XP [E1].", False),
        ("Rum Deal, Cook's Assistant and Swan Song each give 7,000 Farming XP [E1].", False),
    ],
)
def test_what_each_gives_is_true_of_every_one(
    synced: Client,
    upstream: FakeUpstream,
    wiki: FakeWiki,
    model: ScriptedModel,
    answer: str,
    is_kept: bool,
) -> None:
    song = "Swan Song"
    others = [row for row in DATA["buckets"]["quest_rewards"] if row["page_name"] != song]
    wiki.buckets["quest_rewards"] = [*others, lamp(song, "Farming", 7000, "")]
    quests = [row for row in DATA["buckets"]["infobox_quest"] if row["page_name"] != song]
    wiki.buckets["infobox_quest"] = [*quests, {"page_name": song, "name": song}]
    assert download(synced, "infobox_quest", "quest_rewards")["last_sync"]["status"] == "ok"
    names = ("Rum Deal", song, "Back to my Roots")
    player = play(synced, upstream, **dict.fromkeys(names, "STARTED"))
    model.calls(("get_quest_xp_rewards", {"skill": "Farming"}))
    model.says(answer)
    assert (answer in player.post("/ask", question="Quests?")["text"]) is is_kept


def test_mining_level_survives_the_ore_to_mine_join() -> None:
    from rs3_workbench.adapters.wiki_catalogues import _mines

    page = {"page_name": "Drakolith rock"}
    for level in (60, "60", [60]):
        (mine,) = _mines(
            {
                "infobox_ore": [{**page, "ore": ["Drakolith"], "level": level}],
                "infobox_mine_location": [{**page, "site": "Wilderness (level 14) volcano mine"}],
                "resource_locations": [],
            }
        )
        assert (mine["item_name"], mine["skill"], mine["level"]) == ("Drakolith", "Mining", 60)
