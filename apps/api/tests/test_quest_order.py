"""The wiki's optimal quest order: reading it, and keeping the last good copy."""

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from rs3_workbench.adapters.quest_order import (
    OPTIMAL_ORDER_PAGE,
    ORDER_PARSER_VERSION,
    QuestOrderEntry,
    parse_quest_order,
)
from rs3_workbench.adapters.wiki_pages import PageSource
from rs3_workbench.db import migrations
from rs3_workbench.db.connection import Database, open_knowledge
from rs3_workbench.db.knowledge import get_state, set_state
from rs3_workbench.db.quest_order import (
    ORDER_STATE,
    QuestOrderState,
    load_quest_order,
    quest_order_state,
)
from rs3_workbench.sync.incremental import WikiSync
from rs3_workbench.sync.seed import golden_quest_order, seed_golden
from tests.fakes import FakeClock, FakeWiki, hold_guides, order_text

# Rows copied from the live page, with the oddities it really has.
TABLE = """
{| class="wikitable lighttable oqg-table" data-tableid="OQG"
|+RuneScape Quest Guide
|- style="height:5em;" <!-- ensure the text fits -->
! Quest/Activity
! Additional info
! Length
|- data-rowid="Swept Away"
|{{QuestIcon|Swept Away}} <sup>[[Swept Away/Quick guide|(Quick Guide)]]</sup>
|<!-- North Draynor--> Use the {{sc|Skill}} goulash on {{sc|Farming}}
|Short to Medium
|<ref group="n">1 quest point instead of 2 after [[Witch's Potion (miniquest)|it]].</ref>{{Optimal Quest/qp|2}}
|{{Optimal Quest|farming=110}}
|-
! colspan="6" | Complete the [[Anachronia base camp]] tutorial
{{Optimal Quest/train|necromancy|24}}
|- data-rowid="Pharaoh's Folly
|{{QuestIcon|Pharaoh's Folly}} <sup>[[Pharaoh's Folly/Quick guide|(Quick Guide)]]</sup>
|{{NA}}
|<!-- Required for something --> Medium
|{{Optimal Quest/qp|<!-- was 1 -->2}}
|{{Optimal Quest|agility=60000|thieving=60000}}
|- data-rowid="Qualification - Assistant"
|[[File:Qualification_icon.png|width=25]] [[Qualification - Assistant]]
|Train {{sc|Archaeology}} [[Archaeology]] to 40, needed for {{QuestIcon|Not a row}}
|{{NA}}
|{{NA}}
|- data-rowid="Civil War I (miniquest)"
|{{QuestIcon|Civil War I (miniquest)|txt=Civil War I}} <sup>(Quick Guide)</sup>
|Miniquest; required for [[Succession]]. Train {{sc|Archaeology}} [[Archaeology]]
|Short
|{{NA}}
|{{NA}}
|- data-rowid="Swept Away"
|{{QuestIcon|swept Away}}
|Listed twice
|Long
|{{Optimal Quest/qp|9}}
|- data-rowid="Broken"
|{{QuestIcon|Unclosed
|Short
|- data-rowid="Last"
|{{QuestIcon|Last}}
|}
"""  # noqa: E501


def source(text: str) -> PageSource:
    return PageSource(OPTIMAL_ORDER_PAGE, 584122, 7, text)


def pages(knowledge: Database) -> list[str]:
    with knowledge.read() as conn:
        return [entry.quest_page for entry in load_quest_order(conn)]


def state(knowledge: Database) -> QuestOrderState:
    with knowledge.read() as conn:
        found = quest_order_state(conn)
    assert found
    return found


# ------------------------------------------------------------------------------- parsing


def test_quests_are_found_by_their_icon() -> None:
    order = parse_quest_order(source(TABLE))
    assert order.entries == [
        QuestOrderEntry(
            rank=1,
            quest_page="Swept Away",
            length="Short to Medium",
            qp=2,
            note="Use the XP goulash on Farming",
        ),
        QuestOrderEntry(rank=2, quest_page="Pharaoh's Folly", length="Medium", qp=2),
        QuestOrderEntry(
            rank=3,
            quest_page="Civil War I (miniquest)",
            length="Short",
            note="Miniquest; required for Succession. Train Archaeology",
        ),
        QuestOrderEntry(rank=4, quest_page="Last"),
    ]


def rows(*rows: str) -> str:
    return '{| class="oqg-table"\n! Quest\n' + "".join(f"|-\n{row}\n" for row in rows) + "|}"


def test_only_the_quest_column_of_its_own_table_counts() -> None:
    text = rows(
        "|{{QuestIcon|Real}}\n|{{QuestIcon|In a note}} first\n|Short",
        "|Train [[Agility]] to 40\n|{{QuestIcon|Needs that}} needs it\n|{{NA}}",
        "|[[File:Icon.png]] {{QuestIcon|Not first}}",
    )
    other = '{| class="wikitable"\n|-\n|{{QuestIcon|Another table}}\n|}'
    order = parse_quest_order(source(f"{other}\n{text}\n{other}"))
    assert [(e.rank, e.quest_page) for e in order.entries] == [(1, "Real")]
    assert parse_quest_order(source(other)).entries == []


@pytest.mark.parametrize(
    ("icon", "page"),
    [
        ("{{QuestIcon|1=Foo}}", "Foo"),
        ("{{QuestIcon| 1 = foo |txt=Bar}}", "Foo"),
        ("{{QuestIcon|2=x|Foo}}", "Foo"),
        ("{{QuestIcon|2=x}}", None),
        ("{{QuestIcon}}", None),
    ],
)
def test_arguments_may_be_numbered(icon: str, page: str | None) -> None:
    order = parse_quest_order(source(rows(f"|{icon}")))
    assert [entry.quest_page for entry in order.entries] == ([page] if page else [])


@pytest.mark.parametrize(
    ("value", "qp"),
    [
        ("0", 0),
        ("1=5", 5),
        ("100", 100),
        ("101", None),
        ("-1", None),
        ("2.5", None),
        ("many", None),
        ("", None),
        ("9" * 22, None),
        ("9" * 5000, None),
    ],
)
def test_impossible_quest_points_are_unknown(value: str, qp: int | None) -> None:
    text = rows(f"|{{{{QuestIcon|Foo}}}}\n|\n|Short\n|{{{{Optimal Quest/qp|{value}}}}}")
    (entry,) = parse_quest_order(source(text)).entries
    assert (entry.quest_page, entry.qp) == ("Foo", qp)


def test_a_page_without_the_table_has_no_entries() -> None:
    assert parse_quest_order(source("#REDIRECT [[Somewhere]]")).entries == []


def test_the_bundled_order_is_complete() -> None:
    order = golden_quest_order()
    assert order.parser_version == ORDER_PARSER_VERSION
    assert [entry.rank for entry in order.entries] == list(range(1, 303))
    by_page = {entry.quest_page: entry for entry in order.entries}
    assert by_page["Cook's Assistant"].rank == 3
    assert by_page["Plague's End"].length == "Long to Very Long"


# ---------------------------------------------------------------------------- the upgrade


def test_an_older_database_gains_the_columns_and_is_marked_out_of_date(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "knowledge.db"
    first, *_ = migrations.load_migrations("knowledge")
    with monkeypatch.context() as patch:
        patch.setattr("rs3_workbench.db.connection.load_migrations", lambda _name: [first])
        old = open_knowledge(path)
        with old.write() as conn:
            conn.execute(
                "INSERT INTO quests (page_name, name, source_hash) VALUES ('Old', 'Old', '')"
            )
            for name, coverage in (("infobox_quest", "full"), ("infobox_item", "full")):
                set_state(conn, f"bucket:{name}", {"coverage": coverage, "origin": "wiki"})
        old.close()

    db = open_knowledge(path)
    with db.read() as conn:
        assert conn.execute("SELECT removal_date FROM quests").fetchone()[0] is None
        assert get_state(conn, "bucket:infobox_quest")["is_stale"] is True
        assert "is_stale" not in get_state(conn, "bucket:infobox_item")
        assert load_quest_order(conn) == []
    db.close()
    with closing(sqlite3.connect(path)) as conn:
        newest = migrations.load_migrations("knowledge")[-1].version
        assert conn.execute("SELECT max(version) FROM schema_migrations").fetchone() == (newest,)


# ------------------------------------------------------------------------------- syncing


def serve_quests(wiki: FakeWiki, text: str | None = None, revid: int = 50) -> None:
    wiki.buckets["infobox_quest"] = [{"page_name": "Alpha", "name": "Alpha", "id": 1}]
    if text is not None:
        wiki.pages[OPTIMAL_ORDER_PAGE] = (revid, text)


async def test_the_order_comes_along_with_the_quest_catalogue(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    serve_quests(wiki, order_text("Alpha", "Beta"))
    report = await sync.sync_buckets(["infobox_quest"])
    assert (report.status, report.warnings) == ("ok", [])
    assert report.bucket_rows == {"infobox_quest": 1}
    assert report.pages_refreshed == [OPTIMAL_ORDER_PAGE]
    assert pages(knowledge)[:2] == ["Alpha", "Beta"]
    assert wiki.count("rvprop") == 2  # optimal order plus Module:Questreq/data
    held = state(knowledge)
    assert (held.origin, held.revid, held.page_id) == ("wiki", 50, wiki.id_of(OPTIMAL_ORDER_PAGE))


async def test_other_catalogues_dont_ask_for_it(sync: WikiSync, wiki: FakeWiki) -> None:
    wiki.buckets["infobox_item"] = []
    await sync.sync_buckets(["infobox_item"])
    assert wiki.count("rvprop") == 0


@pytest.mark.parametrize("trouble", ["short", "missing", "failing"])
async def test_a_bad_page_never_replaces_a_good_order(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, trouble: str
) -> None:
    serve_quests(wiki, order_text("Alpha"))
    wiki.buckets["infobox_artefact"] = []
    await sync.sync_buckets(["infobox_quest"])
    before = (pages(knowledge), state(knowledge))

    match trouble:
        case "short":
            wiki.pages[OPTIMAL_ORDER_PAGE] = (51, order_text("Alpha", total=99))
        case "missing":
            del wiki.pages[OPTIMAL_ORDER_PAGE]
        case "failing":
            wiki.fail_when = "rvprop"
    report = await sync.sync_buckets(["infobox_quest", "infobox_artefact"])

    assert "Kept the saved quest order" in report.warnings[0]
    assert (pages(knowledge), state(knowledge)) == before
    # The catalogues themselves are none the worse for it.
    assert report.status == "ok"
    assert report.bucket_rows == {"infobox_quest": 1, "infobox_artefact": 0}


async def test_absurd_quest_points_dont_stop_a_sync(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki
) -> None:
    serve_quests(wiki, order_text("Alpha").replace("qp|1", f"qp|{'9' * 22}", 1))
    report = await sync.sync_buckets(["infobox_quest"])
    assert (report.status, report.warnings) == ("ok", [])
    with knowledge.read() as conn:
        assert [entry.qp for entry in load_quest_order(conn)[:2]] == [None, 1]
        assert get_state(conn, "last_sync")["status"] == "ok"


@pytest.mark.parametrize("is_incremental", [False, True])
@pytest.mark.parametrize(("total", "is_kept"), [(100, True), (271, True), (272, False)])
async def test_an_order_that_lost_many_quests_is_refused(
    sync: WikiSync,
    knowledge: Database,
    wiki: FakeWiki,
    clock: FakeClock,
    total: int,
    is_kept: bool,
    is_incremental: bool,
) -> None:
    await synced(sync, wiki, clock)
    before = (pages(knowledge), state(knowledge))
    assert len(before[0]) == 302
    wiki.change(1, OPTIMAL_ORDER_PAGE)
    wiki.pages[OPTIMAL_ORDER_PAGE] = (51, order_text("Beta", total=total))
    report = await (
        sync.run_incremental() if is_incremental else sync.sync_buckets(["infobox_quest"])
    )
    assert report.status == "ok"
    if is_kept:
        assert (pages(knowledge), state(knowledge)) == before
        assert OPTIMAL_ORDER_PAGE not in report.pages_refreshed
        (warning,) = report.warnings
        assert f"only {total} quests found" in warning
        assert "where there were 302" in warning
    else:
        assert (len(pages(knowledge)), state(knowledge).revid) == (total, 51)


async def test_a_first_order_is_held_against_the_bundled_one(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki
) -> None:
    serve_quests(wiki, order_text("Alpha", total=100))
    report = await sync.sync_buckets(["infobox_quest"])
    assert "Kept the saved quest order" in report.warnings[0]
    assert pages(knowledge) == []


async def test_small_losses_dont_add_up(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    await synced(sync, wiki, clock)
    for revid, total in ((51, 275), (52, 250)):
        wiki.pages[OPTIMAL_ORDER_PAGE] = (revid, order_text(total=total))
        await sync.sync_buckets(["infobox_quest"])
    assert (len(pages(knowledge)), state(knowledge).revid) == (275, 51)


async def test_replacing_the_catalogue_keeps_the_order(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    seed_golden(knowledge, clock=clock)
    serve_quests(wiki)  # and no order page
    await sync.sync_buckets(["infobox_quest"])
    assert len(pages(knowledge)) == 302


async def synced(sync: WikiSync, wiki: FakeWiki, clock: FakeClock) -> None:
    serve_quests(wiki, order_text("Alpha", "Beta"))
    await sync.sync_buckets(["infobox_quest"])
    clock.advance(hours=1)
    wiki.queries.clear()


async def test_an_edit_is_followed(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    await synced(sync, wiki, clock)
    wiki.change(1, "Unrelated")
    assert (await sync.run_incremental()).pages_refreshed == []
    assert [q["titles"] for q in wiki.queries if "rvprop" in q] == ["Module:Questreq/data"]

    clock.advance(hours=1)
    wiki.change(2, OPTIMAL_ORDER_PAGE)
    wiki.pages[OPTIMAL_ORDER_PAGE] = (51, order_text("Beta", "Alpha"))
    report = await sync.run_incremental()
    assert report.pages_refreshed == [OPTIMAL_ORDER_PAGE]
    assert pages(knowledge)[:2] == ["Beta", "Alpha"]
    assert state(knowledge).revid == 51


async def test_a_move_is_followed(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    await synced(sync, wiki, clock)
    wiki.move(1, OPTIMAL_ORDER_PAGE, "Quests/Optimal order")
    await sync.run_incremental()
    assert state(knowledge).page_name == "Quests/Optimal order"

    clock.advance(hours=1)
    wiki.change(2, "Quests/Optimal order")
    wiki.pages["Quests/Optimal order"] = (52, order_text("Gamma"))
    await sync.run_incremental()
    assert pages(knowledge)[0] == "Gamma"


@pytest.mark.parametrize("trouble", ["short", "deleted"])
async def test_a_bad_edit_is_not(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock, trouble: str
) -> None:
    await synced(sync, wiki, clock)
    wiki.change(1, OPTIMAL_ORDER_PAGE)
    if trouble == "short":
        wiki.pages[OPTIMAL_ORDER_PAGE] = (51, "A whole new layout")
    else:
        del wiki.pages[OPTIMAL_ORDER_PAGE], wiki.ids[OPTIMAL_ORDER_PAGE]
    report = await sync.run_incremental()
    assert report.status == "ok"
    assert report.warnings
    assert pages(knowledge)[:2] == ["Alpha", "Beta"]


async def test_an_outage_leaves_the_change_to_be_found_again(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    await synced(sync, wiki, clock)
    wiki.change(1, OPTIMAL_ORDER_PAGE)
    wiki.pages[OPTIMAL_ORDER_PAGE] = (51, order_text("Beta"))
    wiki.fail_when = "rvprop"
    assert (await sync.run_incremental()).status == "failed"
    wiki.fail_when = None
    await sync.run_incremental()
    assert pages(knowledge)[0] == "Beta"


async def test_a_real_catalogue_gets_the_real_order(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    """As when it was downloaded by a version that didn't know about the order."""
    serve_quests(wiki)
    await sync.sync_buckets(["infobox_quest"])
    seed_golden(knowledge, clock=clock)
    assert state(knowledge).origin == "fixture"

    clock.advance(hours=1)
    wiki.pages[OPTIMAL_ORDER_PAGE] = (50, order_text("Alpha"))
    assert OPTIMAL_ORDER_PAGE in (await sync.run_incremental()).pages_refreshed
    assert pages(knowledge)[0] == "Alpha"
    assert state(knowledge).origin == "wiki"


async def test_an_unchanged_bundled_order_isnt_fetched(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    hold_guides(knowledge, wiki, clock)
    assert (await sync.run_incremental()).pages_refreshed == []
    assert [q["titles"] for q in wiki.queries if q.get("rvprop") == "ids|content"] == [
        "Module:Questreq/data"
    ]


@pytest.mark.parametrize("changes", [{"parser_version": 0}, {"fetched_at": "2026-12-01T00:00:00Z"}])
async def test_an_order_read_long_ago_or_otherwise_is_read_again(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock, changes: dict[str, Any]
) -> None:
    await synced(sync, wiki, clock)
    with knowledge.write() as conn:
        set_state(conn, ORDER_STATE, {**get_state(conn, ORDER_STATE), **changes})
    assert (await sync.run_incremental()).pages_refreshed == [OPTIMAL_ORDER_PAGE]
    assert state(knowledge).parser_version == ORDER_PARSER_VERSION


async def test_an_order_that_is_also_a_saved_page_is_still_followed(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    await synced(sync, wiki, clock)
    wiki.pages[OPTIMAL_ORDER_PAGE] = (51, order_text("Beta"))
    await sync.fetch_page(OPTIMAL_ORDER_PAGE)  # so the page is newer than the order
    clock.advance(days=45)
    with knowledge.write() as conn:  # not merely because it is old
        fetched_at = clock().strftime("%Y-%m-%dT%H:%M:%SZ")
        set_state(conn, ORDER_STATE, {**get_state(conn, ORDER_STATE), "fetched_at": fetched_at})
    report = await sync.run_incremental()
    assert report.mode == "full_verification"
    assert pages(knowledge)[0] == "Beta"


async def test_sample_data_never_replaces_the_wikis_order(
    sync: WikiSync, knowledge: Database, wiki: FakeWiki, clock: FakeClock
) -> None:
    await synced(sync, wiki, clock)
    seed_golden(knowledge, clock=clock)
    assert pages(knowledge)[:2] == ["Alpha", "Beta"]
    assert state(knowledge).origin == "wiki"
