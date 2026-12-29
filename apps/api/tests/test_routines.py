"""UTC resets, World Pulse and the daily/weekly tracker."""

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from rs3_workbench.clock import iso
from rs3_workbench.modules.routines.schedules import (
    EVENTS,
    next_daily_reset,
    next_weekly_reset,
    reset_key,
)
from tests.fakes import Client, FakeClock, FakeUpstream

BY_ID = {event.id: event for event in EVENTS}


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


@pytest.mark.parametrize(
    ("now", "daily", "weekly"),
    [
        ("2026-12-22T23:59:59", "2026-12-23T00:00:00Z", "2026-12-23T00:00:00Z"),  # Tuesday
        ("2026-12-23T00:00:00", "2026-12-24T00:00:00Z", "2026-12-30T00:00:00Z"),  # Wednesday
        ("2026-12-31T12:00:00", "2027-01-01T00:00:00Z", "2027-01-06T00:00:00Z"),
    ],
)
def test_resets(now: str, daily: str, weekly: str) -> None:
    assert iso(next_daily_reset(at(now))) == daily
    assert iso(next_weekly_reset(at(now))) == weekly


def test_reset_keys_change_exactly_at_the_reset() -> None:
    moment = at("2026-01-01T00:00:00")
    for _ in range(800):
        for cadence, following in (
            ("daily", next_daily_reset(moment)),
            ("weekly", next_weekly_reset(moment)),
        ):
            before = following - timedelta(seconds=1)
            assert reset_key(cadence, moment) == reset_key(cadence, before)  # type: ignore[arg-type]
            assert reset_key(cadence, before) != reset_key(cadence, following)  # type: ignore[arg-type]
        moment += timedelta(hours=17)
    assert reset_key("daily", at("2026-12-23T10:00:00")) == "2026-12-23"
    assert reset_key("weekly", at("2026-12-23T10:00:00")) == "2026-W52"


@pytest.mark.parametrize(
    ("event", "now", "expected"),
    [
        ("sinkholes", "2026-12-23T10:29:59", "2026-12-23T10:30:00Z"),
        ("sinkholes", "2026-12-23T10:30:00", "2026-12-23T11:30:00Z"),
        ("supply_run", "2026-12-23T00:02:00", "2026-12-23T00:05:00Z"),
        ("supply_run", "2026-12-23T12:05:00", "2026-12-24T00:05:00Z"),
        # Before the March 2026 update these ran hourly.
        ("wilderness_flash_events", "2026-03-15T21:10:00", "2026-03-15T22:00:00Z"),
        ("guthixian_cache", "2026-03-15T21:10:00", "2026-03-15T22:00:00Z"),
    ],
)
def test_event_countdowns(event: str, now: str, expected: str) -> None:
    upcoming = BY_ID[event].next_start(at(now))
    assert upcoming is not None
    assert iso(upcoming) == expected


def test_no_countdown_to_events_the_game_removed(client: Client) -> None:
    for event in ("wilderness_flash_events", "guthixian_cache"):
        assert BY_ID[event].next_start(at("2026-03-15T23:30:00")) is None
        assert BY_ID[event].next_start(at("2026-12-23T10:00:00")) is None
    cards = {card["id"]: card for card in client.add_account("Main A").get("/pulse")}
    assert cards["wilderness_flash_events"]["state"] == "retired"
    assert cards["guthixian_cache"]["state"] == "on_demand"
    assert cards["wilderness_flash_events"]["changes_at"] is None


def test_pulse_fits_the_account(client: Client) -> None:
    def cards(mode: str, *, is_members: bool = True) -> set[str]:
        player = client.add_account(f"{mode[:8]} {is_members}"[:12], mode, is_members=is_members)
        return {card["id"] for card in player.get("/pulse")}

    assert "supply_run" in cards("main")
    assert "supply_run" not in cards("ironman")
    assert cards("main", is_members=False) == {"daily_reset", "weekly_reset"}


def test_voice_of_seren_is_cached_and_never_shown_late(
    client: Client, upstream: FakeUpstream, clock: FakeClock
) -> None:
    player = client.add_account("Main A")
    reported = clock()

    def feed(_: httpx.Request) -> httpx.Response:
        payload = {"timestamp": iso(reported), "district1": "Cadarn", "district2": "Crwys"}
        return httpx.Response(200, json=payload)

    def voice() -> tuple[str, str]:
        card = next(c for c in player.get("/pulse") if c["id"] == "voice_of_seren")
        return card["state"], card["value"]

    def asked() -> int:
        return sum(r.url.host == "api.weirdgloop.org" for r in upstream.requests)

    assert voice()[0] == "unavailable"  # offline
    upstream.handlers["api.weirdgloop.org"] = feed
    clock.advance(minutes=2)
    assert voice() == ("live", "Cadarn & Crwys")
    count = asked()
    assert voice() == ("live", "Cadarn & Crwys")
    assert asked() == count

    clock.advance(hours=1)  # the feed still reports the last hour
    assert voice()[0] == "unavailable"


def test_tracker_counts_and_resets(client: Client, clock: FakeClock) -> None:
    a, b = client.add_account("Main A"), client.add_account("Main B")
    daily, weekly = a.get("/routines")
    assert (daily["cadence"], weekly["cadence"]) == ("daily", "weekly")

    def count(player: Client, routine: str) -> int:
        boards = player.get("/routines")
        return next(r["count"] for b in boards for r in b["routines"] if r["id"] == routine)

    a.put("/routines/sinkholes/progress", count=1, reset_key=daily["reset_key"])
    a.put("/routines/penguins/progress", count=1, reset_key=weekly["reset_key"])
    a.put("/routines/sinkholes/progress", 422, count=3, reset_key=daily["reset_key"])
    assert (count(a, "sinkholes"), count(b, "sinkholes")) == (1, 0)

    clock.advance(days=1)  # Wednesday to Thursday: only dailies reset
    assert (count(a, "sinkholes"), count(a, "penguins")) == (0, 1)
    a.put("/routines/sinkholes/progress", 409, count=1, reset_key=daily["reset_key"])


def test_routines_fit_the_account(client: Client) -> None:
    def ids(player: Client) -> set[str]:
        return {r["id"] for board in player.get("/routines") for r in board["routines"]}

    assert "supply-run" in ids(client.add_account("Main A"))
    assert "supply-run" not in ids(client.add_account("Iron A", "ironman"))
    assert ids(client.add_account("Free A", is_members=False)) == {"daily-challenge"}


def test_custom_routines_are_private(client: Client) -> None:
    a, b = client.add_account("Main A"), client.add_account("Main B")
    mine = a.post("/routines", 201, title="Check farm", cadence="daily")
    assert mine["is_custom"] is True
    assert "Check farm" not in str(b.get("/routines"))
    b.request("DELETE", f"/routines/{mine['id']}", 404)
    a.request("DELETE", "/routines/sinkholes", 404)
    a.request("DELETE", f"/routines/{mine['id']}", 204)


def test_routine_pages_and_custom_details(client: Client) -> None:
    player = client.add_account("Main A")
    daily, weekly = player.get("/routines")
    pages = {r["id"]: r["wiki_page"] for b in (daily, weekly) for r in b["routines"]}
    assert len(pages) == 20
    assert all(pages.values())
    assert pages["sinkholes"] == "Sinkhole"
    assert pages["soul-obelisks"] == "Soul obelisk (Menaphos)"
    assert pages["jadinkos"] == "Herblore Habitat"
    draft = dict(title="Check trees", cadence="daily", target_count=4, note="Bring seeds")
    mine = player.post(
        "/routines", 201, **draft, wiki_page="https://runescape.wiki/w/Tree_patch#Locations"
    )
    assert mine["wiki_page"] == "Tree patch"
    assert mine in player.get("/routines")[0]["routines"]
    assert mine["note"] == "Bring seeds"
    assert mine["target_count"] == 4
    assert (
        player.post("/routines", 201, **draft, wiki_page="fruit_tree")["wiki_page"] == "Fruit tree"
    )
    for bad in ("https://other.example/w/Test", "http://runescape.wiki/w/Ore", "x" * 201):
        player.post("/routines", 422, **draft, wiki_page=bad)
    player.post("/routines", 422, **{**draft, "title": "   "})
    json_headers = {"Content-Type": "application/json"}
    for bad_body in (
        {**draft, "wiki_page": "\ud800"},
        {**draft, "wiki_page": "Ore\udfff"},
        {**draft, "wiki_page": "https://runescape.wiki/w/\ud800"},
        {**draft, "title": "Bad\ud800title"},
        {**draft, "note": "Bad\ud800note"},
    ):
        player.request(
            "POST",
            "/routines",
            422,
            content=json.dumps(bad_body),
            headers=json_headers,
        )
