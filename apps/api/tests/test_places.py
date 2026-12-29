"""Where a wiki page says that something is, and how long that is remembered."""

import asyncio
import json
import threading
from html import escape
from pathlib import Path
from typing import Any

import pytest

from rs3_workbench.adapters import wiki_places
from rs3_workbench.adapters.wiki_places import WikiPlace, parse_place
from rs3_workbench.db import migrations, places
from rs3_workbench.db.connection import Database, open_knowledge
from rs3_workbench.db.places import FALLBACK_MAP_VERSION, map_version
from rs3_workbench.errors import NotFoundError, UpstreamError
from rs3_workbench.sync.incremental import WikiSync
from tests.fakes import Client, FakeClock, FakeUpstream, FakeWiki

WIKI = "runescape.wiki"
TILES = "https://maps.runescape.wiki/rs/versions/2026-12-20/map_icon_squares/28/2/0_50_54.png"

# As the wiki darkens everything but Bob's shop, and then outlines the shop.
WORLD_MASK = [[0, 0], [6500, 0], [6500, 13000], [0, 13500], [0, 0]]
SHOP = [[3229, 3210], [3234, 3210], [3234, 3201], [3227, 3201], [3227, 3206], [3229, 3206]]


def attributes(x: Any, y: Any, *overlays: str, **data: Any) -> str:
    data = {"lon": x, "lat": y, "zoom": 2, "mapid": 28, "plane": 0, **data}
    data["overlays"] = json.dumps(overlays)
    return " ".join(f'data-{name}="{escape(str(value))}"' for name, value in data.items())


def drawn(x: Any, y: Any, *overlays: str, tiles: str = TILES, **data: Any) -> str:
    """A map that is shown on the page."""
    return (
        f'<a class="mw-kartographer-map center" style="background-image: url({tiles})" '
        f"{attributes(x, y, *overlays, **{'width': 300, 'height': 300, **data})}></a>"
    )


def link(x: Any, y: Any, text: str = "Show on map", **data: Any) -> str:
    """One that opens when it is clicked."""
    return f'<a class="mw-kartographer-maplink" {attributes(x, y, "_g", **data)}>{text}</a>'


def infobox(**cells: str) -> str:
    rows = "".join(
        f'<tr><td data-attr-param="{name}">{html}</td></tr>' for name, html in cells.items()
    )
    return f'<table class="rsw-infobox">{rows}</table>'


def table(*rows: tuple[str, ...]) -> str:
    cells = ("".join(f"<td>{cell}</td>" for cell in row) for row in rows)
    return f'<table class="wikitable">{"".join(f"<tr>{row}</tr>" for row in cells)}</table>'


def page(html: str, live: Any = None, title: str = "Bob") -> dict[str, Any]:
    return {
        "parse": {
            "title": title,
            "pageid": 7,
            "revid": 42,
            "displaytitle": f"<i>{title}</i>",
            "text": f'<div class="mw-parser-output">{html}</div>',
            "jsconfigvars": {"wgKartographerLiveData": live} if live is not None else [],
        }
    }


def parse(html: str, live: Any = None, title: str = "Bob") -> WikiPlace:
    return parse_place(page(html, live, title))


def shape(kind: str, coordinates: Any, **properties: Any) -> dict[str, Any]:
    feature = {
        "type": "Feature",
        "geometry": {"type": kind, "coordinates": coordinates},
        "properties": {"mapID": 28, "plane": 0, **properties},
    }
    return {"_g": [{"type": "FeatureCollection", "features": [feature]}]}


# ---------------------------------------------------------------------------------- the maps


def test_a_building_is_outlined_without_the_world_around_it() -> None:
    (spot,) = parse(drawn(3230, 3205, "_g"), shape("Polygon", [WORLD_MASK, SHOP])).spots
    assert (spot.x, spot.y, spot.plane, spot.map_id, spot.zoom) == (3230, 3205, 0, 28, 2)
    assert spot.polygons == [[tuple(corner) for corner in SHOP]]
    assert spot.points == []
    assert spot.label == "Bob"


def test_only_what_belongs_to_this_map_is_marked_on_it() -> None:
    live = shape("MultiPoint", [[3230, 3205], [3232.04, 3206], [3232.04, 3206], [3900, 3205]])
    live["_g"][0]["features"].append(
        shape("Point", [3231, 3205], mapID=677)["_g"][0]["features"][0]
    )
    live["_other"] = shape("Point", [3233, 3205])["_g"]
    (spot,) = parse(drawn(3230, 3205, "_g"), live).spots
    assert spot.points == [(3230, 3205), (3232, 3206)]


def test_the_pin_goes_to_what_is_marked_when_the_map_is_centred_elsewhere() -> None:
    (spot,) = parse(drawn(3230, 3205, "_g"), shape("Point", [3240, 3215])).spots
    assert (spot.x, spot.y) == (3240, 3215)


def test_only_so_much_is_marked() -> None:
    ring = [[3000 + i % 100, 3000 + i // 100] for i in range(1000)]
    live = shape("MultiPolygon", [[ring[i:] + ring[:i]] for i in range(30)])
    live["_g"].append(shape("MultiPoint", ring)["_g"][0])
    (spot,) = parse(drawn(3050, 3005, "_g"), live).spots
    assert len(spot.points) == wiki_places.MAX_POINTS
    assert len(spot.polygons) == wiki_places.MAX_POLYGONS
    assert all(len(ring) <= wiki_places.MAX_VERTICES for ring in spot.polygons)


def test_a_table_of_places_to_gather() -> None:
    """These only link to their maps, and what is marked on those is not in the page."""
    place = parse(
        table(
            ("Mining Guild", "Falador", "2", link(3045, 9746, mapid=18)),
            ("Trahaearn mine", "Prifddinas", "3", link(2220, 3330, mapid=231, plane=1)),
            ("Wilderness", "", "1", link(3060, 3884)),
            ("New Varrock", "", "1", link(3213, 3428, mapid=677)),
        ),
        title="Runite rock",
    )
    assert [(s.label, s.map_id, s.plane) for s in place.spots] == [
        ("Wilderness", 28, 0),  # what one can walk to is first
        ("Trahaearn mine", 231, 1),
        ("Mining Guild", 18, 0),
        ("New Varrock", 677, 0),
    ]


def test_the_same_place_is_listed_once() -> None:
    place = parse(
        infobox(map=drawn(2220, 3330, mapid=231))
        + table(("Mine", link(2221, 3331, mapid=28)), ("Mine", link(2300, 3330)))
        + table(("Mine", link(2400, 3330))),
        title="Rock",
    )
    assert [(s.label, s.x) for s in place.spots] == [
        ("Mine", 2300),
        ("Mine (2)", 2400),
        ("Rock", 2220),  # neither its own name nor "Mine" was right for both
    ]


def test_only_so_many_places_are_listed() -> None:
    rows = [(f"Mine number {i}", link(1000 + 10 * i, 3000)) for i in range(50)]
    assert len(parse(table(*rows)).spots) == wiki_places.MAX_SPOTS


@pytest.mark.parametrize(
    "bad",
    [
        {"x": "NaN"},
        {"x": "1e3"},
        {"y": -5},
        {"y": 999_999},
        {"x": ""},
        {"plane": 4},
        {"mapid": -5},
        {"mapid": 999_999},
    ],
)
def test_a_map_of_nowhere_is_left_out(bad: dict[str, Any]) -> None:
    assert parse(drawn(**{"x": 3230, "y": 3205, **bad})).spots == []


@pytest.mark.parametrize(
    "live",
    [
        [],
        {},
        {"_g": None},
        {"_g": [{"features": "x"}]},
        {"_g": [{"features": [{"geometry": {"type": "Point", "coordinates": ["a", None]}}]}]},
        {"_g": [{"geometry": {"type": "Polygon", "coordinates": [[[1, 2]], "x", [None] * 4]}}]},
        {"_g": [{"geometry": {"type": "Polygon", "coordinates": 5}, "properties": []}]},
    ],
)
def test_marks_that_make_no_sense_leave_the_map(live: Any) -> None:
    (spot,) = parse(drawn(3230, 3205, "_g"), live).spots
    assert (spot.x, spot.points, spot.polygons) == (3230, [], [])


def test_zoom_stays_within_what_there_are_tiles_for() -> None:
    zooms = [parse(drawn(3230, 3205, zoom=zoom)).spots[0].zoom for zoom in (-9, 1, 9, "x")]
    assert zooms == [-2, 1, 3, 2]


# ------------------------------------------------------------------------- what is said of it


def test_a_person() -> None:
    place = parse(
        infobox(
            image='<img src="/images/thumb/Bob.png/200px-Bob.png?a1" alt="Bob the smith"'
            ' data-file-width="2400">',
            location='<a href="/w/Bank">Bob&#39;s Axes</a><sup class="reference">[1]</sup><br>'
            "Lumbridge",
            map=drawn(3230, 3205),
        )
        + "<p> </p><p><b>Bob</b> sells axes.<sup class='reference'>[2]</sup> He has a cat.</p>"
    )
    assert (place.title, place.page, place.page_id, place.revid) == ("Bob", "Bob", 7, 42)
    assert place.kind == "place"
    assert place.summary == "Bob sells axes."
    assert place.location_text == "Bob's Axes, Lumbridge"
    assert place.image_url == "https://runescape.wiki/images/thumb/Bob.png/200px-Bob.png?a1"
    assert place.image_large_url == "https://runescape.wiki/images/thumb/Bob.png/800px-Bob.png?a1"
    assert place.image_alt == "Bob the smith"
    assert place.map_version == "2026-12-20"


def test_a_long_first_sentence_is_cut_between_words() -> None:
    summary = parse(f"<p>{'word ' * 100}</p>").summary
    assert len(summary) <= 200
    assert summary.endswith("word…")


@pytest.mark.parametrize(
    "src",
    [
        "https://evil.example/images/x.png",
        "//evil.example/images/x.png",
        "http://runescape.wiki/images/x.png",
        "https://runescape.wiki.evil.example/images/x.png",
        "https://a:b@runescape.wiki/images/x.png",
        "https://runescape.wiki:8443/images/x.png",
        "javascript:alert(1)",
        "data:image/png;base64,AAAA",
        "/w/Special:Random",
        "https://maps.runescape.wiki/images/x.png",
        "https://runescape.wiki",
        "/images/",
        "/images",
        "/",
        "",
        "/imagesque/x.png",
        "/images//x.png",
        "/images/../w/Special:Random",
        "/images/a/%2e%2E/%2e%2e/w/x.png",
        "/images/..%2fw/x.png",
        "/images/..%5cw/x.png",
        "/images/a\x01.png",
    ],
)
def test_only_the_wikis_own_pictures_are_shown(src: str) -> None:
    place = parse(infobox(image=f'<img src="{src}">'))
    assert place.image_url is place.image_large_url is None


def test_nothing_that_is_said_is_html() -> None:
    sneaky = "&lt;img src=x onerror=alert(1)&gt; <script>alert(2)</script><style>a{}</style>here."
    place = parse(infobox(location=sneaky, map=drawn(3230, 3205)) + f"<p>{sneaky}</p>")
    # It is text, which the app shows as such.
    assert place.summary == place.location_text == "<img src=x onerror=alert(1)> here."


def test_a_name_that_several_share() -> None:
    entries = "".join(
        f'<li><a href="/w/Cook_({i})">Cook ({i})</a>, who cooks in <b>place {i}</b></li>'
        for i in range(12)
    )
    place = parse(
        '<ul><li><a href="/w/File:Cook.png">A picture</a></li>'
        '<li><a class="new" href="/w/Nobody">Nobody</a></li>'
        '<li><a href="https://evil.example/w/Cook">Elsewhere</a></li>'
        f'{entries}</ul><table class="messagebox disambig"></table>',
        title="Cook",
    )
    assert place.kind == "disambiguation"
    assert len(place.choices) == 8
    assert place.choices[0].model_dump() == {
        "title": "Cook (0)",
        "page": "Cook (0)",
        "description": "who cooks in place 0",
    }


def test_what_is_no_longer_in_the_game_is_not_a_place() -> None:
    notice = (
        '<table class="messagebox obsolete"><tr><td><strong>Romeo was removed. This page is kept '
        'for historical purposes. See <a href="/w/Gunnar">Gunnar</a>.</strong></td></tr></table>'
    )
    place = parse(notice + infobox(map=drawn(3230, 3205)), title="Romeo")
    assert (place.kind, place.spots) == ("not_found", [])
    assert "historical purposes" in place.summary
    assert [choice.page for choice in place.choices] == ["Gunnar"]
    later = parse(infobox(map=drawn(3230, 3205)) + "<h2>Then</h2>" + notice)
    assert later.kind == "place"


def test_a_quest_is_where_it_starts() -> None:
    start = '<table><tr><td data-attr-param="startDisp">Speak to the Cook. {}</td></tr></table>'
    place = parse(start.format(link(3208, 3213)) + drawn(2800, 3400), title="Cook's Assistant")
    assert [(s.label, s.x) for s in place.spots] == [("Start point", 3208)]
    assert place.location_text == "Speak to the Cook"
    unmapped = parse(start.format('<a href="/w/Cook">Cook</a>') + drawn(2800, 3400))
    assert unmapped.spots == []
    assert [choice.page for choice in unmapped.choices] == ["Cook"]


@pytest.mark.parametrize(
    "answer", [{}, {"parse": None}, {"parse": {"title": "Bob"}}, {"parse": {"title": 1, "text": 1}}]
)
def test_an_answer_that_makes_no_sense(answer: dict[str, Any]) -> None:
    with pytest.raises(UpstreamError):
        parse_place(answer)


@pytest.mark.parametrize("html", ["", "<", "<!---->", "plain"])
def test_a_page_that_says_nothing(html: str) -> None:
    payload = page("")
    payload["parse"]["text"] = html
    assert parse_place(payload).spots == []


# ---------------------------------------------------------------------------------- the API


@pytest.fixture
def reader(client: Client, upstream: FakeUpstream, wiki: FakeWiki) -> Client:
    upstream.handlers[WIKI] = wiki.answer
    return client.add_account("Main A")


def put(wiki: FakeWiki, title: str, html: str = "", revid: int = 1, live: Any = None) -> None:
    text = f'<div class="mw-parser-output">{html}</div>'
    config = {} if live is None else {"wgKartographerLiveData": live}
    wiki.render(title, text, revid, jsconfigvars=config)


def test_a_card(reader: Client, wiki: FakeWiki) -> None:
    put(wiki, "Bob", infobox(location="Lumbridge", map=drawn(3230, 3205, "_g")), 42)
    card = reader.get("/places/resolve", title="https://runescape.wiki/w/Bob")
    assert (card["kind"], card["title"], card["url"]) == (
        "place",
        "Bob",
        "https://runescape.wiki/w/Bob",
    )
    assert (card["revid"], card["from_cache"]) == (42, False)
    assert (card["fetched_at"], card["map_version"]) == ("2026-12-23T10:15:00Z", "2026-12-20")
    assert card["spots"][0]["map_name"] == "RuneScape Surface"
    assert "text" not in card
    assert "html" not in card
    assert card["travel"][0]["id"] == "lodestone-lumbridge"
    assert card["travel"][0]["distance_tiles"] is not None
    assert reader.get("/places/resolve", title="Bob")["from_cache"] is True
    (query,) = wiki.queries
    assert (query["action"], query["page"], query["redirects"]) == ("parse", "Bob", "1")
    assert query["prop"] == "text|jsconfigvars|displaytitle|revid"


def test_ways_there_are_each_characters_own(reader: Client, wiki: FakeWiki) -> None:
    put(wiki, "Bob", drawn(3209, 3495))
    other = reader.add_account("Main B")
    reader.put(f"/accounts/{reader.account_id}/unlocks", **{"lodestone:varrock": True})
    mine, theirs = (who.get("/places/resolve", title="Bob") for who in (reader, other))
    assert [
        {way["id"]: way["availability"] for way in card["travel"]}["lodestone-varrock"]
        for card in (mine, theirs)
    ] == ["available", "unknown"]
    assert {**mine, "travel": 0, "from_cache": 0} == {**theirs, "travel": 0, "from_cache": 0}


def test_a_place_that_is_not_there(reader: Client, wiki: FakeWiki) -> None:
    card = reader.get("/places/resolve", title="Nowhere")
    assert (card["kind"], card["title"], card["spots"], card["travel"]) == (
        "not_found",
        "Nowhere",
        [],
        [],
    )


@pytest.mark.parametrize(
    ("asked", "tried"),
    [
        ("Mining Guild (60 Mining)", ["Mining Guild (60 Mining)", "Mining Guild"]),
        ("Dwarven Mine, Falador", ["Dwarven Mine, Falador", "Dwarven Mine"]),
    ],
)
def test_a_name_with_more_to_it(
    reader: Client, wiki: FakeWiki, asked: str, tried: list[str]
) -> None:
    put(wiki, tried[-1], drawn(3230, 3205))
    assert reader.get("/places/resolve", title=asked)["page"] == tried[-1]
    assert [query["page"] for query in wiki.queries] == tried
    assert reader.get("/places/resolve", title=asked)["from_cache"] is True


@pytest.mark.parametrize("title", ["", "x" * 201, "https://evil.example/w/Bob", "a|b"])
def test_only_titles_are_asked_for(reader: Client, wiki: FakeWiki, title: str) -> None:
    reader.get("/places/resolve", 422, title=title)
    assert wiki.queries == []


def test_a_wiki_that_does_not_answer(reader: Client, upstream: FakeUpstream) -> None:
    upstream.handlers.clear()
    assert reader.get("/places/resolve", 502, title="Bob")["error"]["code"] == "upstream_error"


# -------------------------------------------------------------------------------- the cache


def saved(knowledge: Database) -> list[str]:
    with knowledge.read() as conn:
        rows = conn.execute("SELECT page_name FROM place_cards ORDER BY page_name")
        return [row[0] for row in rows]


async def read(sync: WikiSync, title: str = "Bob") -> tuple[str, bool]:
    place, from_cache = await sync.read_place(title)
    return place.page.summary, from_cache


async def test_a_card_is_good_for_a_week_or_until_there_is_a_better(
    sync: WikiSync, wiki: FakeWiki, clock: FakeClock
) -> None:
    put(wiki, "Bob", "<p>Old.</p>")
    assert await read(sync) == ("Old.", False)
    put(wiki, "Bob", "<p>New.</p>", 2)
    clock.advance(days=6, hours=23)
    assert await read(sync) == ("Old.", True)
    clock.advance(hours=1)
    wiki.fail_when = "parse"
    assert await read(sync) == ("Old.", True)
    wiki.fail_when = None
    assert await read(sync) == ("New.", False)
    clock.advance(days=7)
    del wiki.rendered["Bob"]
    with pytest.raises(NotFoundError):
        await read(sync)


async def test_an_edit_seen_by_a_sync_lets_go_of_the_card(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    await sync.run_incremental()
    clock.advance(hours=1)
    for title in ("Bob", "Untouched", "Target"):
        put(wiki, title, "<p>Old.</p>")
    wiki.rendered["Redirect"] = wiki.rendered["Target"]
    for title in ("Bob", "Untouched", "Redirect"):
        await read(sync, title)
    assert await read(sync, "Target") == ("Old.", True)
    clock.advance(minutes=30)
    wiki.change(1, "Bob")
    wiki.change(2, "Redirect")
    put(wiki, "Bob", "<p>New.</p>", 2)
    assert (await sync.run_incremental()).status == "ok"
    assert saved(knowledge) == ["Target", "Untouched"]
    assert await read(sync) == ("New.", False)
    assert (await read(sync, "Redirect"))[1] is False
    clock.advance(days=31)
    assert (await sync.run_incremental()).mode == "full_verification"
    assert saved(knowledge) == []


async def test_a_slow_read_does_not_undo_a_newer_one(
    sync: WikiSync, wiki: FakeWiki, monkeypatch: pytest.MonkeyPatch
) -> None:
    has_answer, release = asyncio.Event(), threading.Event()
    loop, original = asyncio.get_running_loop(), wiki_places.parse_place

    def slow(payload: dict[str, Any]) -> WikiPlace:
        if "Old" in payload["parse"]["text"]:
            loop.call_soon_threadsafe(has_answer.set)
            assert release.wait(10)
        return original(payload)

    monkeypatch.setattr(wiki_places, "parse_place", slow)
    put(wiki, "Bob", "<p>Old.</p>")
    first = asyncio.create_task(read(sync))
    await has_answer.wait()
    put(wiki, "Bob", "<p>New.</p>", 2)
    assert await read(sync) == ("New.", False)
    release.set()
    assert (await first)[0] == "New."
    assert await read(sync) == ("New.", True)
    assert sync.places.reads == []


async def test_what_was_read_before_a_sync_is_not_kept(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, monkeypatch: pytest.MonkeyPatch
) -> None:
    put(wiki, "Bob", "<p>Old.</p>")
    original = wiki_places.parse_place
    slots = []

    def during(payload: dict[str, Any]) -> WikiPlace:
        slots.append(sync.reserve())
        return original(payload)

    monkeypatch.setattr(wiki_places, "parse_place", during)
    assert await read(sync) == ("Old.", False)
    assert saved(knowledge) == []
    sync.release(slots[0])


async def test_the_ones_nobody_looks_at_make_room(
    sync: WikiSync,
    knowledge: Database,
    wiki: FakeWiki,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(places, "MAX_PLACES", 3)
    for title in ("One", "Two", "Three", "Four"):
        put(wiki, title)
    for title in ("One", "Two", "Three", "One", "Four"):
        await read(sync, title)
        clock.advance(minutes=1)
    assert saved(knowledge) == ["Four", "One", "Three"]


async def test_what_an_earlier_version_made_of_it_is_never_served(
    sync: WikiSync, wiki: FakeWiki, monkeypatch: pytest.MonkeyPatch
) -> None:
    put(wiki, "Bob")
    await read(sync)
    monkeypatch.setattr(places, "PLACE_VERSION", places.PLACE_VERSION + 1)
    wiki.fail_when = "parse"
    with pytest.raises(UpstreamError):
        await read(sync)


async def test_the_newest_map_tiles_seen_anywhere_are_used(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki
) -> None:
    async def version_after(title: str, seen: str) -> str:
        put(wiki, title, drawn(1, 1, tiles=TILES.replace("2026-12-20", seen)))
        await read(sync, title)
        with knowledge.read() as conn:
            return map_version(conn)

    assert await version_after("None", "latest") == FALLBACK_MAP_VERSION
    assert await version_after("One", "2026-12-20") == "2026-12-20"
    assert await version_after("Older", "2026-12-15") == "2026-12-20"
    # Which would otherwise never be replaced by a real one.
    assert await version_after("Not yet", "2099-01-01") == "2026-12-20"
    assert await version_after("Never", "2026-12-32") == "2026-12-20"


def test_an_older_database_gets_the_tables(tmp_path: Path) -> None:
    path = tmp_path / "older.db"
    known = migrations.load_migrations("knowledge")
    with pytest.MonkeyPatch.context() as patch:
        older = [m for m in known if m.version <= 5]
        patch.setattr("rs3_workbench.db.connection.load_migrations", lambda _name: older)
        db = open_knowledge(path)
        with db.write() as conn:
            conn.execute(
                "INSERT INTO sync_state (key, value_json, updated_at) VALUES ('kept', '1', '')"
            )
        db.close()
    db = open_knowledge(path)
    with db.read() as conn:
        assert conn.execute("SELECT max(version) FROM schema_migrations").fetchone()[0] == max(
            m.version for m in known
        )
        assert conn.execute("SELECT count(*) FROM place_cards").fetchone()[0] == 0
        assert conn.execute("SELECT value_json FROM sync_state WHERE key = 'kept'").fetchone()
    db.close()
