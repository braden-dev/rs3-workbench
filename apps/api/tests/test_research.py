"""Finding things out on the wiki, and for this character: what two players really asked.

The pages are the wiki's own of December 2026, with only some of their sections.
"""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from rs3_workbench.adapters.wiki_html import MAX_TITLE_CHARS
from rs3_workbench.adapters.wiki_pages import (
    MAX_SEARCH_HITS,
    MAX_SNIPPET_CHARS,
    WikiSection,
    parse_rendered,
    parse_search,
)
from rs3_workbench.adapters.wiki_text import (
    MAX_LEAD_CHARS,
    MAX_SECTION_CHARS,
    find_section,
    read_introduction,
    read_section,
    size_of,
)
from rs3_workbench.db.knowledge import replace_bucket
from rs3_workbench.errors import UpstreamError
from rs3_workbench.llm.follow_up import is_follow_up
from rs3_workbench.llm.grounding import FULLY_WITHHELD, PARTLY_WITHHELD
from rs3_workbench.llm.tool_registry import MAX_ITEM_REQUESTS, MAX_WIKI_REQUESTS
from tests.fakes import Client, FakeUpstream, FakeWiki, ScriptedModel, chat, serve_players
from tests.test_places import drawn, infobox
from tests.test_quest_browser import quest as quest_row

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "havenhythe.json").read_text())
PAGES: dict[str, dict[str, Any]] = {page["title"]: page for page in FIXTURE["pages"]}
CANOES, AMBERFELL, QUEST = "Canoe station (Havenhythe)", "Amberfell", "Secrets of Amberfell"
FARMING = "Ironman Mode/Guide/Farming"
WIKI = "runescape.wiki"

BY_CANOE = (
    "How can I use the canoe station in wendlewick to go to amberfell? I can only select the #1 "
    "option right now?"
)
AT_ALL = (
    "how do I get to amberfell in the first place? I just have wendlewick, how else can I get "
    "there? there's a broken bridge, or can I access it from the north?"
)
TRAIN = "best way to train Farming, currently lvl 20"
MUST_I = "do I have to complete the quest to go to Amberfell?"

Call = tuple[str, dict[str, Any]]


@pytest.fixture
def havenhythe(upstream: FakeUpstream, wiki: FakeWiki) -> FakeWiki:
    upstream.handlers[WIKI] = wiki.answer
    wiki.rendered |= PAGES
    wiki.found |= FIXTURE["searches"]
    return wiki


def lines_of(page: str, heading: str) -> list[str]:
    rendered = parse_rendered({"parse": PAGES[page]})
    (section,) = find_section(rendered.sections, heading)
    text = read_section(rendered.html, section)
    assert text
    return text.lines


def research(
    player: Client, model: ScriptedModel, question: str, *rounds: list[Call], says: str, **body: Any
) -> tuple[dict[str, Any], list[str]]:
    """The answer as it was stored, and what the model was told by its tools."""
    model.turns.clear()
    for calls in rounds:
        model.calls(*calls)
    model.says(says)
    events = chat(player, question, **body)
    assert events[-1]["type"] == "done"
    return events[-1]["message"], model.tool_results()


def kept_whole(message: dict[str, Any], says: str) -> bool:
    assert message["error"] is None, message
    ids = {card["id"]: card["title"] for card in message["cards"]}
    assert PARTLY_WITHHELD not in message["content"], (message["content"], ids)
    return message["content"] == says


# ------------------------------------------------------------------------ reading a page


def test_a_page_begins_with_its_lists_and_without_its_box() -> None:
    rendered = parse_rendered({"parse": PAGES[CANOES]})
    introduction = read_introduction(rendered.html)
    assert introduction.summary.startswith("The canoe stations are scenery")
    assert (
        "The station in Amberfell must be repaired using 6 maple planks and 20 steel nails "
        "(requires level 40 Construction)" in introduction.lines
    )
    assert any("18 willow planks" in line for line in introduction.lines)
    # Not the page this is, and where the other one is.
    assert introduction.lines[-1].endswith("in Misthalin, see Canoe station.")
    assert not any("Examine" in line or "edit the article" in line for line in introduction.lines)


def test_a_section_reads_like_what_it_says() -> None:
    way = lines_of(AMBERFELL, "Getting there")
    assert way[0] == "Fairy ring code DLP"
    assert any(line.endswith("then take a canoe 4") for line in way)
    (broken, repaired) = lines_of(AMBERFELL, "Access")
    assert "out of commission" in broken
    assert "[16]" not in broken
    assert "6 maple planks and 20 steel nails" in repaired


def test_a_table_names_its_columns_and_keeps_numbers_with_what_they_count() -> None:
    keys = lines_of(CANOES, "Locations")
    assert keys[3].startswith("Key press: 4; Location: Amberfell")
    repair = lines_of("Dilapidated canoe station", "Repair")
    (amberfell,) = (line for line in repair if "(Amberfell)" in line)
    # Of the skills there is only a picture. And 750 experience isn't level 750.
    assert "Skills: 40 Construction; XP: 750 Construction XP" in amberfell
    assert "Materials: 6 × Maple plank, 20 × Steel nails" in amberfell


def test_a_box_of_requirements() -> None:
    (needs,) = (line for line in lines_of(QUEST, "Overview") if line.startswith("Requirements"))
    assert "Secrets of Amberfell, Hearts of Sanguine, Visions of Havenhythe" in needs
    assert "30 Construction, 35 Herblore, 32 Hunter, 28 Slayer" in needs


def read(html: str, anchor: str = "A", level: int = 2) -> list[str]:
    section = WikiSection(index="1", level=level, line="A", anchor=anchor)
    text = read_section(html, section)
    assert text
    return text.lines


def test_shapes_of_text() -> None:
    before = '<div><p>Before.</p><h2 id="wiki-sec-A">A</h2>'
    after = '<h2 id="wiki-sec-B">B</h2><p>After.</p></div>'
    html = (
        "Loose <b>text</b>.<ul><li>One<ul><li>Two</li></ul></li></ul>"
        "<h3>Sub</h3><dl><dt>Term</dt><dd>What it is</dd></dl>"
        '<table class="wikitable"><tr><th>Item</th><th>Quantity</th><th>Price</th></tr>'
        '<tr><td rowspan="2">Rune bar</td><td>5</td><td>14</td></tr>'
        "<tr><td>7</td><td>N/A</td></tr></table>"
        '<table><tr><th>Skill</th><th>Level</th></tr><tr><td>Mining</td><td>40 <sup title="x">'
        "(b)</sup></td></tr></table><table><tr><th>Leader</th><td>Sorrel</td></tr></table>"
        '<ol class="references"><li>A book</li></ol>'
    )
    assert read(before + html + after) == [
        "Loose text.",
        "One",
        "– Two",
        "Sub:",
        "Term",
        "What it is",
        "Item: 5 × Rune bar; Price: 14 coins",
        "Item: 7 × Rune bar; Price: N/A",
        "Skill: 40 Mining",
        "Leader: Sorrel",
    ]


def test_only_so_much_of_a_section() -> None:
    items = "".join(f"<li>Something or other, number {n}</li>" for n in range(500))
    html = f'<h2 id="wiki-sec-A">A</h2><ul>{items}</ul><h3>Below</h3><p>Text</p>'
    text = read_section(html, WikiSection(index="1", level=2, line="A", anchor="A"))
    assert text
    assert size_of([*text.lines, text.goes_on]) <= MAX_SECTION_CHARS
    assert text.goes_on == "(The section goes on. Its parts can be read by name: Below)"
    long = read_introduction(f"<p>{'word ' * 5000}</p>")
    assert size_of(long.lines) <= MAX_LEAD_CHARS


def put(wiki: FakeWiki, title: str, text: str, *headings: tuple[int, str, str]) -> None:
    sections = [
        {"index": str(at), "level": level, "line": line, "anchor": anchor}
        for at, (level, line, anchor) in enumerate(headings, start=1)
    ]
    wiki.rendered[title] = {
        **{"title": title, "pageid": 1, "revid": 1, "displaytitle": title},
        **{"text": text, "sections": sections},
    }


HATNOTE = f'<div class="hatnote">{"Long hatnote. " * 1000}</div>'
MANY = [(3, f"Entry for {n}", f"Entry_for_{n}") for n in range(200)]
SUBHEADINGS = "".join(f'<h3 id="{anchor}">{line}</h3>' for _, line, anchor in MANY)


@pytest.mark.parametrize(
    ("section", "text", "headings", "limit", "keeps"),
    [
        ("intro", f"{HATNOTE}<p>Good morning.</p>", [], MAX_LEAD_CHARS, "Good morning."),
        ("intro", f"{HATNOTE}<p>{'word ' * 900}</p>", MANY, MAX_LEAD_CHARS, "Long hatnote."),
        ("intro", "<p>Hi there.</p>", [(2, "Wide " * 600, "W")], MAX_LEAD_CHARS, "Hi there."),
        ("none", "<p>Hi there.</p>", MANY, MAX_LEAD_CHARS, "no section of that name"),
        (
            *("Access", f'<h2 id="Access">Access</h2><p>{"Topic " * 600}</p>{SUBHEADINGS}'),
            *([(2, "Access", "Access"), *MANY], MAX_SECTION_CHARS, "can be read by name: Entry"),
        ),
        ("Entry", "<p>Hi there.</p>", MANY, MAX_SECTION_CHARS, "Several sections"),
    ],
)
def test_nothing_on_a_page_gets_past_the_limit(
    player: Client,
    model: ScriptedModel,
    havenhythe: FakeWiki,
    section: str,
    text: str,
    headings: list[tuple[int, str, str]],
    limit: int,
    keeps: str,
) -> None:
    put(havenhythe, "Review", text, *headings)
    calls: list[Call] = [("read_wiki_section", {"title": "Review", "section": section})]
    message, (told,) = research(player, model, "?", calls, says="Fine.")
    assert keeps in told
    assert len(told) <= limit
    assert size_of(message["cards"][0]["facts"]) <= limit


def test_nesting_and_nonsense_are_survived() -> None:
    deep = "<div>" * 3000 + "<p>Text here</p>" + "</div>" * 3000
    assert isinstance(read_introduction(deep).lines, list)
    wide = '<table><tr><td colspan="999" rowspan="999">Text here</td></tr><tr></tr></table>'
    assert read(f'<h2 id="wiki-sec-A">A</h2>{wide}') == ["Text here"]
    assert read_introduction("").lines == []


@pytest.mark.parametrize(
    ("wanted", "found"),
    [
        ("Access", "Access"),
        (" access ", "Access"),
        ("getting-there", "Getting there"),
        ("Getting_there", "Getting there"),
        ("Ferns finds", "Fern's Finds"),
        ("butcher", "The Butcher of Amberfell"),
        ("the access section", "Access"),
        ("Requirements", None),
        ("a", None),
        ("?", None),
    ],
)
def test_a_heading_needn_t_be_exact(wanted: str, found: str | None) -> None:
    sections = find_section(parse_rendered({"parse": PAGES[AMBERFELL]}).sections, wanted)
    assert [section.line for section in sections] == ([found] if found else [])


# ------------------------------------------------------------------------- the tools


def test_search_results_are_plain_text(
    player: Client, model: ScriptedModel, havenhythe: FakeWiki
) -> None:
    calls: list[Call] = [("search_wiki", {"query": "  wendlewick   canoe station "})]
    message, (told,) = research(player, model, "Canoes?", calls, says="There are some.")
    (card,) = message["cards"]
    assert (card["kind"], card["title"]) == ("search", "Wiki search: wendlewick canoe station")
    assert card["facts"][0].startswith("Dilapidated canoe station — dilapidated canoe stations are")
    assert f"- {CANOES} — the six canoe stations starts as" in told
    assert not any(mark in told for mark in ("<", "&#", "&amp;", "searchmatch"))
    assert message["tool_events"][0]["label"] == "Searching the wiki for wendlewick canoe station"
    (query,) = havenhythe.queries
    wanted = {"action": "query", "list": "search", "srnamespace": "0", "srlimit": "6"}
    assert wanted.items() <= query.items()
    assert query["srsearch"] == "wendlewick canoe station"


def test_nothing_found_is_said(player: Client, model: ScriptedModel, havenhythe: FakeWiki) -> None:
    _, (told,) = research(player, model, "?", [("search_wiki", {"query": "zzz"})], says="No.")
    assert "The wiki has nothing for these words" in told


def test_a_snippet_is_tidied_and_cut() -> None:
    snippet = '\n<span class="searchmatch">Tom&#039;s</span>  &quot;Trove&quot; ( 1) , '
    snippet += "a " * 400
    (hit, bare) = parse_search(
        {"query": {"search": [{"title": "Tom", "snippet": snippet}, {"title": "Ann"}]}}
    )
    assert hit.snippet.startswith('Tom\'s "Trove" (1), a a')
    assert len(hit.snippet) <= MAX_SNIPPET_CHARS
    assert bare.snippet == ""
    for payload in ({}, {"query": {"search": [{"snippet": "x"}]}}, {"query": {"search": ["x"]}}):
        with pytest.raises(UpstreamError):
            parse_search(payload)


def test_a_snippet_has_no_script_or_style_in_it() -> None:
    snippet = "<script>Omitted instructions.</script><style>Hidden.</style><b>Actual</b> text"
    hits = parse_search({"query": {"search": [{"title": "Test", "snippet": snippet}] * 8}})
    assert {hit.snippet for hit in hits} == {"Actual text"}
    assert len(hits) == MAX_SEARCH_HITS == 6  # whatever the wiki sends


def test_searches_are_counted_and_not_led_elsewhere(
    boot: Callable[..., Client], model: ScriptedModel, upstream: FakeUpstream
) -> None:
    server = boot(llm=model, upstream_max_retries=3)
    server.post("/llm/profiles/env/default")
    player = server.add_account("Main A")
    calls: list[Call] = [("search_wiki", {"query": word}) for word in ("one", "two", "three")]

    upstream.handlers[WIKI] = lambda _: httpx.Response(503, headers={"Retry-After": "0"})
    _, told = research(player, model, "?", calls, says="No.")
    assert len(upstream.requests) == MAX_WIKI_REQUESTS == 5
    assert told[2] == "ERROR: That is enough looking up for one answer"

    upstream.requests.clear()
    upstream.handlers[WIKI] = lambda request: httpx.Response(
        301, headers={"Location": str(request.url.copy_with(path="/elsewhere"))}
    )
    _, told = research(player, model, "?", calls, says="No.")
    assert [request.url.path for request in upstream.requests] == ["/api.php"] * 3
    assert all(text == "ERROR: runescape.wiki answered HTTP 301" for text in told)
    assert MAX_ITEM_REQUESTS == 4  # so nine in all, at the very most


def test_the_sections_of_a_page_that_was_read_cost_nothing(
    player: Client, model: ScriptedModel, havenhythe: FakeWiki
) -> None:
    message, told = research(
        player,
        model,
        "Amberfell?",
        [("read_wiki_summary", {"title": AMBERFELL})],
        [
            ("read_wiki_section", {"title": AMBERFELL, "section": "Access"}),
            ("read_wiki_section", {"title": "amberfell", "section": "getting"}),
            ("read_wiki_section", {"title": AMBERFELL, "section": "Requirements"}),
            ("read_wiki_section", {"title": AMBERFELL, "section": "intro"}),
        ],
        says="Look below.",
    )
    assert len(havenhythe.queries) == 1
    summary, access, getting, missing = message["cards"]  # the introduction is the first again
    assert "Sections: Getting there, Access, Shops" in summary["facts"]
    assert "Parts of Shops: The Butcher of Amberfell, Fern's Finds" in summary["facts"][-1]
    # All of it for the model, and a line or two for the player.
    assert summary["ui_data"]["summary"].startswith("Amberfell is a small village")
    assert len(summary["ui_data"]["summary"]) <= 300 < len(summary["facts"][0])
    assert (access["title"], access["subject"]) == ("Wiki: Amberfell — Access", AMBERFELL)
    assert access["url"] == "https://runescape.wiki/w/Amberfell#Access"
    assert access["ui_data"]["title"] == "Amberfell — Access"
    assert getting["url"].endswith("#Getting_there")
    # Which there is, for the next try, without what was asked for: that is no fact.
    assert missing["title"] == "Wiki: Amberfell — no such section"
    assert "Sections: Getting there, Access, Shops" in missing["facts"]
    assert "Requirements" not in json.dumps(missing)
    assert missing["ui_data"] is None
    assert "[E1] Wiki: Amberfell\n" in told[4]
    labels = [event["label"] for event in message["tool_events"]]
    assert labels[1] == "Reading Access on Amberfell"


@pytest.mark.parametrize(
    ("section", "limit", "title", "says"),
    [
        (None, MAX_LEAD_CHARS, "Wiki: Long title.", "Origin here."),
        ("intro", MAX_LEAD_CHARS, "Wiki: Long title.", "Origin here."),
        ("East", MAX_SECTION_CHARS, "Wiki: Long title.", "Some details."),
        ("Way", MAX_SECTION_CHARS, "Which section of Long title.", "Way out [section #Way_out]"),
        ("none", MAX_LEAD_CHARS, "Wiki: Long title.", "Sections: East, Way in, Way out"),
    ],
)
def test_a_page_with_an_endless_title_can_still_be_read(
    player: Client,
    model: ScriptedModel,
    havenhythe: FakeWiki,
    section: str | None,
    limit: int,
    title: str,
    says: str,
) -> None:
    long = "word " * 2000
    text = f'<p>Origin here.</p><p>{long}</p><h2 id="East">East</h2><p>Some details.</p><p>{long}'
    headings = [(2, "East", "East"), (2, "Way in", "Way_in"), (2, "Way out", "Way_out")]
    put(havenhythe, "Review", text, *headings)
    havenhythe.rendered["Review"]["displaytitle"] = ENDLESS
    call: Call = ("read_wiki_summary", {"title": "Review"})
    if section:
        call = ("read_wiki_section", {"title": "Review", "section": section})
    message, (told,) = research(player, model, "How?", [call], says="Fine.")
    (card,) = message["cards"]
    assert len(told) <= limit
    assert says in told
    assert card["title"].startswith(title)
    assert len(card["title"]) < 250
    # It is still known by its real name.
    assert card["subject"] in ("Review", None)
    assert card["url"].partition("#")[0] == "https://runescape.wiki/w/Review"
    if card["ui_data"]:
        assert card["ui_data"]["page"] == "Review"
        assert len(card["ui_data"]["title"]) < 250


ENDLESS = "Long title. " * 300


def on_the_map(wiki: FakeWiki) -> None:
    box = infobox(location="Lumbridge", map=drawn(3230, 3205, "_g"))
    text = f'<div class="mw-parser-output">{box}<p>Origin here. Bob sells tools.</p></div>'
    wiki.render("Review", text, displaytitle=ENDLESS)


def test_a_place_with_an_endless_title_is_shown_with_a_short_one(
    player: Client, model: ScriptedModel, upstream: FakeUpstream, havenhythe: FakeWiki
) -> None:
    on_the_map(havenhythe)
    answers = []
    for requests in (1, 0):  # the second time it is saved here, title and all
        upstream.requests.clear()
        calls: list[Call] = [("locate_place", {"title": "Review"})]
        message, (told,) = research(player, model, "Where?", calls, says="There.")
        assert len(upstream.requests) == requests
        answers.append(told)
        (card,) = message["cards"]
        data = card["ui_data"]
        name = data["title"]
        assert name.startswith("Long title. Long")
        assert len(name) <= MAX_TITLE_CHARS
        assert (card["title"], data["spot"]["label"]) == (f"Where to find {name}", name)
        assert f"On the map: {name}, {data['spot']['map_name']}" in card["facts"]
        assert ENDLESS.strip() not in json.dumps(message)
        assert len(told) < 1000
        assert (data["spot"]["x"], data["spot"]["y"]) == (3230, 3205)
        assert (card["subject"], data["page"]) == ("Review", "Review")
        assert card["url"] == data["url"] == "https://runescape.wiki/w/Review"
    assert answers[0] == answers[1]


def test_so_are_the_places_to_choose_from(
    player: Client, model: ScriptedModel, havenhythe: FakeWiki
) -> None:
    text = f'<ul><li><a href="/w/Bob">{ENDLESS}</a>, a smith</li><li><a href="/w/Ann">Ann</a></li>'
    notice = '<table class="disambig"></table>'
    havenhythe.render("Review", f'<div class="mw-parser-output">{notice}{text}</ul></div>')
    calls: list[Call] = [("locate_place", {"title": "Review"})]
    message, (told,) = research(player, model, "Where?", calls, says="Which?")
    (card,) = message["cards"]
    assert card["title"] == "“Review” can be any of these"
    long, short = card["facts"]
    assert long.startswith("Long title. Long")
    assert long.endswith("…: a smith")
    assert short == "Ann"
    assert len(told) < 400


def test_a_removed_quest_with_an_endless_title_is_said_to_be_removed(
    player: Client, model: ScriptedModel, havenhythe: FakeWiki
) -> None:
    with player.http.app.state.services.knowledge.write() as conn:  # type: ignore[attr-defined]
        rows = [quest_row("Review", 1, removal_date="26 May 2011")]
        replace_bucket(conn, "infobox_quest", rows)
    on_the_map(havenhythe)
    calls: list[Call] = [("locate_place", {"title": "Review"})]
    message, (told,) = research(player, model, "Where?", calls, says="Gone.")
    assert message["cards"] == []
    assert told.startswith("ERROR: Long title. Long")
    assert "… was removed from the game. Look for the right title" in told
    assert len(told) < MAX_TITLE_CHARS + 100


ACCESS = [
    (2, "East", "East"),
    (3, "Access", "Access"),
    (2, "West", "West"),
    (3, "Access", "Access_2"),
    (3, "Access by sea", "Access_by_sea"),
]


@pytest.fixture
def two_ways_in(havenhythe: FakeWiki) -> FakeWiki:
    says = ("", "Use the bridge.", "", "Use the boat.", "Sail.")
    text = "".join(
        f'<h{level} id="{anchor}">{line}</h{level}><p>{said}</p>'
        for (level, line, anchor), said in zip(ACCESS, says, strict=True)
    )
    put(havenhythe, "Review", text, *ACCESS)
    return havenhythe


@pytest.mark.parametrize(
    ("wanted", "expected"),
    [
        ("Access_2", "Use the boat."),
        ("#Access", "Use the bridge."),
        ("West / Access [section #Access_2]", "Use the boat."),
        ("[section #Access]", "Use the bridge."),
        ("access by sea", "Sail."),
        ("sea", "Sail."),
    ],
)
def test_one_of_two_sections_with_the_same_name(
    player: Client, model: ScriptedModel, two_ways_in: FakeWiki, wanted: str, expected: str
) -> None:
    calls: list[Call] = [("read_wiki_section", {"title": "Review", "section": wanted})]
    message, _ = research(player, model, "How?", calls, says="Fine.")
    assert message["cards"][0]["facts"] == [expected]


@pytest.mark.parametrize(
    ("wanted", "listed"),
    [
        ("Access", ["East / Access [section #Access]", "West / Access [section #Access_2]"]),
        ("ACCESS!", ["East / Access [section #Access]", "West / Access [section #Access_2]"]),
        (
            "acc",
            [
                "East / Access [section #Access]",
                "West / Access [section #Access_2]",
                "West / Access by sea [section #Access_by_sea]",
            ],
        ),
        ("the east and the west", ["East [section #East]", "West [section #West]"]),
    ],
)
def test_nobody_picks_a_section_for_the_model(
    player: Client, model: ScriptedModel, two_ways_in: FakeWiki, wanted: str, listed: list[str]
) -> None:
    calls: list[Call] = [("read_wiki_section", {"title": "Review", "section": wanted})]
    message, (told,) = research(player, model, "How?", calls, says="Fine.")
    (card,) = message["cards"]
    assert card["title"] == "Which section of Review?"
    assert card["facts"][1:] == listed
    assert "Use the" not in told


# -------------------------------------------------------------------- who is playing


def a_group(client: Client, name: str = "Iron") -> Client:
    group = client.post("/groups", 201, name=name, mode="group_ironman")["id"]
    client.add_account("Mate", "group_ironman", group_id=group)
    return client.add_account("Braids", "group_ironman", group_id=group)


def synced(player: Client, upstream: FakeUpstream, rsn: str = "Braids") -> Client:
    quests = [
        ("Visions of Havenhythe", "COMPLETED", True),
        ("Hearts of Sanguine", "STARTED", True),
        (QUEST, "NOT_STARTED", False),
        ("Plague City", "NOT_STARTED", True),
    ]
    skills = {"farming": 20, "hunter": 19, "construction": 30, "herblore": 36, "slayer": 28}
    payload = {
        "name": rsn,
        "skills": {name: {"level": level, "fine_xp": 1} for name, level in skills.items()},
        "quests": {
            str(number): {
                **{"title": title, "status": status, "eligible": is_eligible},
                **{"difficulty": 0, "members": True, "qp": 3},
            }
            for number, (title, status, is_eligible) in enumerate(quests, start=9001)
        },
        **{"qp": 120, "qp_max": 478},
    }
    serve_players(upstream, {rsn: payload})
    player.post(f"/accounts/{player.account_id}/sync")
    return player


def profile(player: Client, model: ScriptedModel) -> dict[str, Any]:
    message, _ = research(player, model, "Who?", [("get_character_profile", {})], says="You.")
    (card,) = message["cards"]
    return card


def test_a_character_is_known_to_the_ai(
    player: Client, model: ScriptedModel, upstream: FakeUpstream
) -> None:
    braids = synced(a_group(player), upstream)
    upstream.requests.clear()
    card = profile(braids, model)
    assert upstream.requests == []
    assert (card["kind"], card["title"]) == ("profile", "Character: Braids")
    assert card["facts"] == [
        "Account: Group Ironman, Members",
        "Trading: can trade with groupmates (Mate) in the group Iron, but with nobody else, and "
        "cannot use the Grand Exchange (except for bonds)",
        "Group: Iron, a Group Ironman group with Mate. Its members can trade items with each other",
        "Skills: Herblore 36, Slayer 28, Farming 20, Construction 30, Hunter 19",
        "Total level 133",
        "Quests: 1 quest completed, 1 quest in progress, 2 quests not started",
        "Quests in progress: Hearts of Sanguine",
        "120 quest points, of 478",
    ]


@pytest.mark.parametrize(
    ("mode", "is_members", "account", "trading"),
    [
        ("main", False, "Main, Free-to-play", "can use the Grand Exchange and trade with anyone"),
        (
            *("ironman", True, "Ironman, Members"),
            "cannot use the Grand Exchange (except for bonds) or trade with other players",
        ),
        (
            *("hardcore_ironman", True, "Hardcore Ironman, Members"),
            "cannot use the Grand Exchange (except for bonds) or trade with other players",
        ),
        (
            *("competitive_gim", True, "Competitive Group Ironman, Members"),
            "can trade with groupmates, but the group isn't set up here; cannot use the Grand "
            "Exchange (except for bonds) or trade with anyone else",
        ),
    ],
)
def test_who_may_trade_with_whom(
    player: Client, model: ScriptedModel, mode: str, is_members: bool, account: str, trading: str
) -> None:
    someone = player.add_account("Someone", mode, is_members=is_members)
    facts = profile(someone, model)["facts"]
    assert facts[:2] == [f"Account: {account}", f"Trading: {trading}"]
    assert facts[2] == "Skills: unknown, as this character was never synced"
    # And the model needn't even ask.
    assert f"Someone ({account})\nTrading: {trading}" in model.requests[0]["messages"][1]["content"]


@pytest.mark.parametrize("mode", ["group_ironman", "competitive_gim", "ironman"])
def test_a_clan_party_is_no_trading_group(player: Client, model: ScriptedModel, mode: str) -> None:
    party = player.post("/groups", 201, name="Friends", mode="clan_party")["id"]
    player.add_account("Friend", group_id=party)
    card = profile(player.add_account("IronBob", mode, group_id=party), model)
    group = (
        "Group: Friends, a clan party with Friend. This is not a trading group: "
        "this character can't trade with its members"
    )
    assert group in card["facts"]
    asked = model.requests[0]["messages"][1]["content"]
    assert group in asked
    if mode != "ironman":
        trading = next(fact for fact in card["facts"] if fact.startswith("Trading: "))
        assert trading.endswith(
            "or trade with anyone else, including the members of the clan party"
        )
        assert trading in asked


def test_what_the_other_kinds_of_group_mean(player: Client, model: ScriptedModel) -> None:
    trades = "Group: Iron, a Group Ironman group with Mate. Its members can trade items with each"
    assert any(fact.startswith(trades) for fact in profile(a_group(player), model)["facts"])
    party = player.post("/groups", 201, name="Friends", mode="clan_party")["id"]
    player.add_account("Friend", "ironman", group_id=party)
    main = profile(player.add_account("Someone", group_id=party), model)
    assert "Group: Friends, a clan party with Friend" in main["facts"]


def test_nobody_is_told_that_groups_can_t_trade(player: Client, model: ScriptedModel) -> None:
    says = "Ask Mate for the planks."
    research(a_group(player), model, "Planks?", says=says)
    system, asked = (model.requests[0]["messages"][at]["content"] for at in (0, 1))
    assert "Group Ironman accounts can trade with the members of their own group" in system
    assert "Trading: can trade with groupmates (Mate) in the group Iron" in asked


# ----------------------------------------------------------------------------- quests


def quest(player: Client, model: ScriptedModel, name: str) -> dict[str, Any]:
    calls: list[Call] = [("get_quest_requirements", {"quest": name})]
    message, _ = research(player, model, "Hm?", calls, says="See below.")
    (card,) = message["cards"]
    return card


def test_a_quest_without_a_saved_guide_is_still_known(
    player: Client, model: ScriptedModel, upstream: FakeUpstream
) -> None:
    braids = synced(a_group(player), upstream)
    card = quest(braids, model, "secrets of amberfell")
    assert (card["title"], card["kind"]) == (f"Quest: {QUEST}", "quest")
    assert card["facts"][:3] == [
        "Quest status: Not started",
        "Quest eligibility: not yet eligible to start (missing skill or quest prerequisites)",
        "1 quest point",  # as the wiki's list has it, which goes before Jagex's
    ]
    assert "section Overview" in card["facts"][-1]
    assert quest(braids, model, "Plague City")["facts"][1] == ("Quest eligibility: ready to start")
    started = quest(braids, model, "Hearts of Sanguine")["facts"]
    assert started[0] == "Quest status: In progress"
    completed = quest(braids, model, "Visions of Havenhythe")["facts"]
    assert completed[0] == "Quest status: Completed"
    assert not any("eligib" in fact for fact in [*started, *completed])


def test_a_quest_with_a_guide_says_how_far_it_is(
    player: Client, model: ScriptedModel, upstream: FakeUpstream
) -> None:
    unsynced = quest(player, model, "Plague's End")["facts"]
    assert unsynced[0] == "Quest status: unknown, as this character was never synced"
    payload = {
        "name": "Iron A",
        "skills": {"mining": {"level": 60, "fine_xp": 1}},
        "quests": {
            "1": {
                **{"title": "Plague's End", "status": "NOT_STARTED", "eligible": False},
                **{"difficulty": 0, "members": True, "qp": 2},
            }
        },
        **{"qp": 1, "qp_max": 400},
    }
    serve_players(upstream, {"Iron A": payload})
    player.post(f"/accounts/{player.account_id}/sync")
    facts = quest(player, model, "Plague's End")["facts"]
    assert facts[0] == "Quest status: Not started"
    assert (
        "Requirement (unmet): Quest eligibility: not yet eligible to start "
        "(missing skill or quest prerequisites)" not in facts
    )
    assert "Requirement (unmet): 75 Mining (this character has 60 Mining)" in facts
    assert not any("Jagex says" in fact for fact in facts)


def test_no_such_quest(player: Client, model: ScriptedModel) -> None:
    calls: list[Call] = [("get_quest_requirements", {"quest": "Zzz"})]
    message, told = research(player, model, "Hm?", calls, says="None.")
    assert (message["cards"], told) == ([], ["Nothing found."])


def ask_for(player: Client, model: ScriptedModel, name: str) -> tuple[list[dict[str, Any]], str]:
    calls: list[Call] = [("get_quest_requirements", {"quest": name})]
    message, (told,) = research(player, model, "Hm?", calls, says="Fine.")
    return message["cards"], told


@pytest.mark.parametrize("name", ["", " ", "\t ", "?", "''"])
def test_a_blank_is_no_quest(player: Client, model: ScriptedModel, name: str) -> None:
    cards, told = ask_for(player, model, name)
    assert cards == []
    assert told.startswith(("ERROR", "Nothing found"))


@pytest.fixture
def slayers(player: Client) -> Client:
    with player.http.app.state.services.knowledge.write() as conn:  # type: ignore[attr-defined]
        rows = [
            quest_row("Dragon Slayer", 1),
            quest_row("Demon Slayer", 2),
            quest_row("Slayer", 3, removal_date="26 May 2011"),
            quest_row("Cook's Assistant", 4),
            quest_row("Father and Son", 5),
            quest_row("Father and Son (miniquest)", 6),
        ]
        replace_bucket(conn, "infobox_quest", rows)
    return player


@pytest.mark.parametrize("name", ["Slayer", "slayer ", "SLAYER (quest)", "Slayer/Quick guide"])
def test_a_removed_quest_isn_t_taken_for_another(
    slayers: Client, model: ScriptedModel, name: str
) -> None:
    assert ask_for(slayers, model, name) == ([], "ERROR: Slayer was removed from the game")


@pytest.mark.parametrize(
    ("name", "quests"),
    [
        ("Slay", ["Demon Slayer", "Dragon Slayer"]),
        ("Assistant", ["Chef's Assistant", "Cook's Assistant"]),
        ("Father", ["Father and Son", "Father and Son (miniquest)"]),
    ],
)
def test_nobody_picks_a_quest_for_the_model(
    slayers: Client, model: ScriptedModel, name: str, quests: list[str]
) -> None:
    (card,), _ = ask_for(slayers, model, name)
    assert (card["title"], card["subject"]) == ("Which quest?", None)
    assert sorted(card["facts"][1:]) == quests
    # Any of which can then be asked for, and nothing is started before that.
    for quest_name in quests:
        assert quest(slayers, model, quest_name)["title"] == f"Quest: {quest_name}"
    launch = {"proposal_type": "launch_quest", "payload": {"quest": name}}
    message, (told,) = research(slayers, model, "Go", [("propose_action", launch)], says="Fine.")
    assert message["proposals"] == []
    assert "That could be any of several quests: " in told


def test_a_part_of_one_name_only_is_enough(slayers: Client, model: ScriptedModel) -> None:
    assert quest(slayers, model, "demon")["title"] == "Quest: Demon Slayer"


# ----------------------------------------------------------------- the run on the side


@pytest.fixture
def in_a_run(player: Client) -> Client:
    player.post("/runs", 201, title="Plague City", steps=["Speak to Edmond in East Ardougne"])
    return player


def evidence(player: Client, model: ScriptedModel, question: str) -> tuple[list[str], str]:
    model.turns.clear()
    model.says("Fine.")
    model.requests.clear()
    answer = player.post("/ask", question=question, run_id=player.get("/runs")[0]["id"])
    return [card["title"] for card in answer["evidence"]], model.requests[0]["messages"][1][
        "content"
    ]


@pytest.mark.parametrize(
    "question",
    [
        *(BY_CANOE, AT_ALL, TRAIN, MUST_I),
        "What are the steps to repair a canoe station?",
        "How do I reset my bank PIN?",
        "How do I continue training Farming?",
        "What do I bring to the Chaos Altar for Prayer training?",
        "What should I do next to train Farming?",
        "I'm stuck at level 40 Farming",
        "What is step 3 of the Farming guide?",
        "How many quest points do I have?",
        "How do I check if my crops are done?",
    ],
)
def test_a_run_is_no_evidence_for_another_question(
    in_a_run: Client, model: ScriptedModel, question: str
) -> None:
    titles, asked = evidence(in_a_run, model, question)
    assert not any("Plague City" in title or "current step" in title for title in titles)
    assert "Edmond" not in asked
    # But it can be asked for.
    hint = "Current open run: Plague City (call get_current_run if the question is about it)"
    assert hint in asked


@pytest.mark.parametrize(
    "question",
    [
        "What's next?",
        "what is the next step",
        "What do I bring?",
        "Where do I go?",
        "I'm stuck",
        "How long is this quest?",
        "Tick off this step",
        "What do I need?",
        "What about my run?",
        "What do I need to bring for this?",
        "What's my current step?",
        "How do I continue?",
        "Pin a reminder to buy planks",
        "Remind me to bank when I get there",
        "I'm stuck on this step",
        "How long is plague city?",
    ],
)
def test_a_run_is_evidence_for_what_is_asked_about_it(
    in_a_run: Client, model: ScriptedModel, question: str
) -> None:
    titles, asked = evidence(in_a_run, model, question)
    assert "Run: Plague City" in titles
    assert "Current open run" not in asked


@pytest.mark.parametrize(
    ("then", "is_still_about_it"),
    [
        ("How do I get there?", True),
        ("What about that?", True),
        ("And the bridge?", True),
        ("Why?", True),
        ("How do I get to Amberfell?", False),
        ("How do I train Farming?", False),
        ("So how do I get to Amberfell, and what is there?", False),
    ],
)
def test_the_run_stays_as_long_as_the_conversation_is_about_it(
    in_a_run: Client, model: ScriptedModel, then: str, is_still_about_it: bool
) -> None:
    selected = in_a_run.get("/runs")[0]["id"]
    first, _ = research(in_a_run, model, "What's next?", says="Go on.", run_id=selected)
    assert "Run: Plague City" in [card["title"] for card in first["cards"]]
    thread = in_a_run.get("/chat/threads")[0]["id"]
    message, _ = research(
        in_a_run, model, then, says="Look below.", thread_id=thread, run_id=selected
    )
    titles = [card["title"] for card in message["cards"]]
    assert ("Run: Plague City" in titles) is is_still_about_it
    assert ("Travel for your current step" in titles) is is_still_about_it


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("OK, how much?", True),
        ("How long does it take?", True),
        ("Do I have to complete the quest to go there?", True),
        ("Is there another way to get there?", True),
        ("What about the northern one?", True),
        ("How do I get there from Varrock?", True),
        ("Yes please", True),
        ("What's next?", False),
        ("And how do I train Farming?", False),
        ("Is there a shop in Varrock?", False),
        ("Is it worth training Farming?", False),
        ("How long does it take to train Farming?", False),
        ("Which quest that gives experience should I do?", False),
        ("What about Farming?", False),
        ("", False),
    ],
)
def test_what_goes_on_with_a_conversation(question: str, expected: bool) -> None:
    assert is_follow_up(question) is expected


def test_somebody_in_the_current_step_is_about_the_run(
    player: Client, model: ScriptedModel
) -> None:
    run = player.post("/quests/launch", 201, quest="Chef's Assistant")
    links = [link["label"] for step in run["steps"][:1] for link in step["detail"].get("links", [])]
    assert links, "the first step should name something"
    titles, _ = evidence(player, model, f"Tell me about {links[0]} please")
    assert f"Run: {run['title']}" in titles


def test_without_ai_the_run_is_there_whatever_is_asked(client: Client) -> None:
    player = client.add_account("Iron A", "ironman")
    run = player.post("/runs", 201, title="Plague City", steps=["Speak to Edmond"])
    answer = player.post("/ask", question=BY_CANOE, run_id=run["id"])
    assert answer["mode"] == "deterministic"
    assert "Run: Plague City" in [card["title"] for card in answer["evidence"]]


def test_without_ai_a_conversation_keeps_what_was_asked_before(client: Client) -> None:
    player = client.add_account("Main A")
    thread = chat(player, "How do I get a rune bar?")[0]["thread"]["id"]
    events = chat(player, "How do I get to Amberfell?", thread_id=thread)
    assert "Getting Rune bar" in [card["title"] for card in events[-1]["message"]["cards"]]


# ----------------------------------------------------------------- what players asked


def test_how_to_get_to_amberfell(
    in_a_run: Client, model: ScriptedModel, havenhythe: FakeWiki
) -> None:
    """Search, read, read on: the question that v0.4.0 had no answer to."""
    # The first card is how to travel to Wendlewick, which is here already.
    says = (
        "You can only select #1 right now because that is the station you are at, and the others "
        "still have to be repaired [E3]. Amberfell is option 4 [E4].\n\n"
        "To use it for the first time:\n\n"
        "- Repair the one in Amberfell: 40 Construction, 6 maple planks, and 20 steel nails [E3].\n"
        "- That means that you have to get there another way first [E5].\n\n"
        "The three Wendlewick stations each take 20 Construction, 6 willow planks and 20 steel "
        "nails [E3]."
    )
    message, told = research(
        in_a_run,
        model,
        BY_CANOE,
        [("search_wiki", {"query": "wendlewick canoe station"})],
        [("read_wiki_summary", {"title": CANOES})],
        [
            ("read_wiki_section", {"title": CANOES, "section": "Locations"}),
            ("read_wiki_section", {"title": AMBERFELL, "section": "Access"}),
        ],
        says=says,
        run_id=in_a_run.get("/runs")[0]["id"],
    )
    assert kept_whole(message, says)
    assert message["cited"] == ["E3", "E4", "E5"]
    assert "Plague City" not in json.dumps(message)
    assert len(havenhythe.queries) == 3
    assert not any(text.startswith("ERROR") for text in told)

    # And then, in the same conversation:
    says = (
        "Not from the north for the first time. The bridge south of Hollow Hill is what is broken, "
        "and you repair it during Secrets of Amberfell [E2].\n\n"
        "1. Start the quest with the ranger at the ruined bridge [E4].\n"
        "2. It needs 30 Construction, 35 Herblore, 32 Hunter and 28 Slayer [E4].\n"
        "3. Once you have been there, use the fairy ring code DLP [E3], or repair the canoe "
        "station with 6 maple planks and 20 steel nails [E2]. It is number 4 [E3]."
    )
    before = len(havenhythe.queries)
    message, _ = research(
        in_a_run,
        model,
        AT_ALL,
        [
            ("read_wiki_section", {"title": AMBERFELL, "section": "Access"}),
            ("read_wiki_section", {"title": AMBERFELL, "section": "Getting there"}),
            ("read_wiki_section", {"title": QUEST, "section": "Overview"}),
        ],
        says=says,
        thread_id=in_a_run.get("/chat/threads")[0]["id"],
        run_id=in_a_run.get("/runs")[0]["id"],
    )
    assert kept_whole(message, says)
    assert "Plague City" not in json.dumps(message)
    assert len(havenhythe.queries) == before + 1  # only the quest is new


def test_how_to_train_farming_and_whether_amberfell_is_open(
    player: Client, model: ScriptedModel, upstream: FakeUpstream, havenhythe: FakeWiki
) -> None:
    braids = synced(a_group(player), upstream)
    upstream.handlers[WIKI] = havenhythe.answer
    braids.post("/runs", 201, title="Plague City", steps=["Speak to Edmond"])
    havenhythe.found["Ironman Farming guide"] = [
        {"title": FARMING, "snippet": "Farming is an important productive skill"}
    ]
    says = (
        "You have 20 Farming [E1], so breed rabbits on your player-owned farm: that is for levels "
        "17–28 and gives 250 experience for each elder one [E3]. Chickens follow at level 28 [E3]. "
        "Nemi Forest has 3 Farming actions a day until level 30 [E3].\n\n"
        "You can't use the Grand Exchange, but Mate can trade you seeds [E1]. Amberfell isn't "
        "open to you yet: Secrets of Amberfell needs 32 Hunter [E5], and you have 19 Hunter [E1]."
    )
    message, told = research(
        braids,
        model,
        TRAIN,
        [("get_character_profile", {}), ("search_wiki", {"query": "Ironman Farming guide"})],
        [("read_wiki_section", {"title": FARMING, "section": "Training"})],
        [
            ("get_quest_requirements", {"quest": QUEST}),
            ("read_wiki_section", {"title": QUEST, "section": "Overview"}),
        ],
        says=says,
    )
    assert kept_whole(message, says)
    assert "Plague City" not in json.dumps(message["cards"])
    assert "not yet eligible to start (missing skill or quest prerequisites)" in told[3]
    assert "Jagex says" not in json.dumps(message)

    says = (
        "Not all of it. You repair the bridge during Secrets of Amberfell, and after your first "
        "visit there is also the fairy ring [E1]. You haven't started it, and can't yet [E2]: "
        "it takes 32 Hunter [E3], but you only have 19 Hunter [E4]."
    )
    message, _ = research(
        braids,
        model,
        MUST_I,
        [
            ("read_wiki_section", {"title": AMBERFELL, "section": "Access"}),
            ("get_quest_requirements", {"quest": QUEST}),
            ("read_wiki_section", {"title": QUEST, "section": "Overview"}),
            ("get_character_profile", {}),
        ],
        says=says,
        thread_id=braids.get("/chat/threads")[0]["id"],
    )
    assert kept_whole(message, says)


def test_made_up_figures_are_still_left_out(
    player: Client, model: ScriptedModel, havenhythe: FakeWiki
) -> None:
    calls: list[Call] = [("read_wiki_section", {"title": AMBERFELL, "section": "Access"})]
    for claim in (
        "It costs 500 gp [E1].",
        "It takes 45 Construction [E1].",
        "It takes 8 maple planks [E1].",
        "You find one at 1/128 [E1].",
    ):
        message, _ = research(player, model, BY_CANOE, calls, says=claim)
        assert (message["content"], message["error"]) == ("", FULLY_WITHHELD)
