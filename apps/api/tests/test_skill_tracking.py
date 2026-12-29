"""Only changes to this character count towards history and goals."""

from datetime import timedelta

import httpx

from rs3_workbench.adapters.jagex_platform import PlayerData, SkillLevel
from rs3_workbench.clock import iso
from rs3_workbench.sync.player_sync import PlayerSync
from tests.fakes import Client, FakeClock, FakeUpstream


def sync(player: Client, clock: FakeClock, xp: float, level: int = 1) -> None:
    player.http.app.state.services.accounts.store_sync(
        player.account_id,
        PlayerData(
            name="A",
            quests={},
            skills={
                "Farming": SkillLevel(level=level, xp=xp),
                "Invention": SkillLevel(level=1, xp=100),
            },
        ),
        clock(),
    )


def test_goals_and_character_scope(client: Client, clock: FakeClock) -> None:
    player = client.add_account("A")
    other = client.add_account("B")
    goal = "/skilling/Farming/goal"
    initial = player.put(goal, target_type="level", target_value=99, note="Cape")
    assert initial["target_xp"] == 13_034_431
    assert initial["current_xp"] is None
    assert not initial["is_complete"]
    sync(player, clock, 10.5)
    clock.advance(hours=2)
    sync(player, clock, 50.5)
    updated = player.put(goal, target_type="xp", target_value=100)
    assert updated["created_at"] == initial["created_at"]
    assert updated["xp_remaining"] == 49.5
    assert updated["progress_pct"] == 50.5
    assert updated["eta_hours"] == 49.5 / 20
    assert player.get("/skilling/farming")["goals"] == [updated]
    assert player.get("/skilling/overview")["goals"] == [updated]
    assert other.get("/skilling/overview")["goals"] == []
    assert other.get("/skilling/history")["points"] == []
    assert player.put(goal, target_type="level", target_value=1)["is_complete"]
    player.request("DELETE", goal, 204)
    assert player.get("/skilling/Farming")["goals"] == []
    for level, xp in [(2, 830), (99, 36073511), (120, 80618654), (150, 194927409)]:
        elite = player.put("/skilling/Invention/goal", target_type="level", target_value=level)
        assert elite["target_xp"] == xp
    assert player.put(goal, target_type="level", target_value=120)["target_xp"] == 104273167


def test_invalid_inputs(client: Client) -> None:
    player = client.add_account("A")
    for skill, kind, value in [
        ("Mining", "level", 0),
        ("Mining", "level", 121),
        ("Invention", "level", 151),
        ("Mining", "xp", 200000001),
        ("Mining", "xp", True),
        ("Mining", "xp", 0.2),
        ("Mining", "bad", 1),
        ("Bad", "level", 1),
    ]:
        player.put(f"/skilling/{skill}/goal", 422, target_type=kind, target_value=value)
    player.put("/skilling/Mining/goal", 422, target_type="xp", target_value=1, note="x" * 121)
    player.request(
        "PUT",
        "/skilling/Mining/goal",
        422,
        headers={"Content-Type": "application/json"},
        content=r'{"target_type":"xp","target_value":1,"note":"\ud800"}',
    )
    player.request("DELETE", "/skilling/Bad/goal", 422)
    player.get("/skilling/history", 422, range="1h")
    player.get("/skilling/history", 422, skill="Bad")


def test_deduplication_and_window_boundary(client: Client, clock: FakeClock) -> None:
    player = client.add_account("A")
    sync(player, clock, 10)
    clock.advance(days=2)
    sync(player, clock, 10)
    clock.advance(hours=1)
    sync(player, clock, 110, 2)
    sync(player, clock, 120, 2)
    clock.advance(hours=1)
    sync(player, clock, 120, 3)
    for window in ["24h", "3d", "7d", "30d", "90d", "1y", "all"]:
        result = player.get("/skilling/history", range=window, skill="Farming")
        assert result["snapshot_count"] == (3 if window == "24h" else 4)
        assert result["last_captured_at"] == iso(clock())
        assert result["total_xp_gained"] == 110
        assert result["levels_gained"] == 2
        assert result["points"][-1]["total_xp"] == 120
        assert result["points"][-1]["cumulative_xp"] == 110
        assert result["by_skill"] == [{"skill": "Farming", "xp_gained": 110, "levels_gained": 2}]
    total = player.get("/skilling/history", range="24h")
    assert total["points"][-1]["total_xp"] == 220
    assert total["points"][-2]["xp_gained"] == 110
    assert total["points"][-1]["levels_gained"] == 1
    assert player.get("/skilling/history", skill="Invention")["total_xp_gained"] == 0
    clock.advance(days=8)
    assert player.get("/skilling/history")["total_xp_gained"] == 0
    goal = player.put("/skilling/Farming/goal", target_type="xp", target_value=300)
    assert goal["eta_hours"] is None


async def test_auto_and_manual_share_baseline(
    client: Client, clock: FakeClock, upstream: FakeUpstream
) -> None:
    player = client.add_account("A")
    services = client.http.app.state.services
    assert not services.player_sync.is_enabled
    poll = PlayerSync(services.accounts, services.jagex, clock, 60)
    assert poll.interval == timedelta(hours=1)
    xp = 20
    upstream.handlers["secure.runescape.com"] = lambda _: httpx.Response(
        200, json={"skills": {"farming": {"level": 1, "fine_xp": xp * 10}}, "quests": {}}
    )
    player.post(f"/accounts/{player.account_id}/sync")
    await poll.check()
    assert len(upstream.requests) == 1
    clock.advance(hours=1)
    await poll.check()
    assert player.get("/skilling/history")["snapshot_count"] == 1
    # A previous release already stored stats but has no history.
    with services.workspace.write() as conn:
        conn.execute("DELETE FROM skill_snapshots")
    xp = 70
    clock.advance(hours=1)
    await poll.check()
    result = player.get("/skilling/history")
    assert (result["snapshot_count"], result["total_xp_gained"]) == (2, 50)


def test_utc_bucket_boundaries_and_gaps(client: Client, clock: FakeClock) -> None:
    player = client.add_account("A")
    sync(player, clock, 10.1)
    clock.advance(hours=3)
    sync(player, clock, 12.3)
    for window, start in [
        ("24h", "2026-12-23T13:00:00Z"),
        ("3d", "2026-12-23T12:00:00Z"),
        ("7d", "2026-12-23T00:00:00Z"),
        ("30d", "2026-12-23T00:00:00Z"),
        ("90d", "2026-12-21T00:00:00Z"),
        ("1y", "2026-12-01T00:00:00Z"),
        ("all", "2026-12-01T00:00:00Z"),
    ]:
        result = player.get("/skilling/history", range=window, skill="Farming")
        assert result["points"][-1]["bucket_start"] == start
        assert result["total_xp_gained"] == 2.2
        if window == "24h":
            assert [p["xp_gained"] for p in result["points"]] == [0, 0, 0, 2.2]
            assert result["avg_xp_per_bucket"] == 0.55
    clock.advance(days=15)
    sync(player, clock, 27.3)
    result = player.get("/skilling/history", range="all", skill="Farming")
    assert [p["bucket_start"] for p in result["points"]] == [
        "2026-12-01T00:00:00Z",
        "2027-01-01T00:00:00Z",
    ]
    assert result["points"][-1]["cumulative_xp"] == 17.2


def test_goal_eta_accounts_for_infrequent_syncs_and_idle_syncs(
    client: Client, clock: FakeClock
) -> None:
    # Steady 100k XP/day with 1M XP remaining -> true ETA is always 10 days (240 h),
    # regardless of whether the player syncs every 3, 7, 14, or 30 days.
    for interval in (3, 7, 14, 30):
        player = client.add_account(f"Sync{interval}")
        xp = 0.0
        sync(player, clock, xp, 1)
        elapsed = 0
        while elapsed < 30:
            step = min(interval, 30 - elapsed)
            clock.advance(days=step)
            elapsed += step
            xp += 100_000 * step
            sync(player, clock, xp, 50)
        goal = player.put(
            "/skilling/Farming/goal", target_type="xp", target_value=int(xp + 1_000_000)
        )
        assert goal["eta_hours"] is not None
        assert abs(goal["eta_hours"] - 240.0) < 0.01

    # Idle syncs advance last_seen_at so a player idle for 25 days (with hourly/daily checks)
    # who then trains 700k XP over the last 7 days gets a 7-day pace (100k/day -> 240 h ETA).
    idle = client.add_account("IdleSync")
    sync(idle, clock, 100_000, 50)
    clock.advance(days=23)
    sync(idle, clock, 100_000, 50)  # unchanged sync right at the 7-day window boundary
    clock.advance(days=7)
    sync(idle, clock, 800_000, 70)
    goal = idle.put("/skilling/Farming/goal", target_type="xp", target_value=1_800_000)
    assert goal["eta_hours"] is not None
    assert abs(goal["eta_hours"] - 240.0) < 0.01


def test_transient_omitted_skill_does_not_spike_history(client: Client, clock: FakeClock) -> None:
    player = client.add_account("Transient")
    sync(player, clock, 500_000, 65)
    clock.advance(hours=1)
    # Simulate a snapshot where Jagex transiently omits Farming
    player.http.app.state.services.accounts.store_sync(
        player.account_id,
        PlayerData(name="Transient", quests={}, skills={"Invention": SkillLevel(level=2, xp=900)}),
        clock(),
    )
    clock.advance(hours=1)
    sync(player, clock, 510_000, 65)
    history = player.get("/skilling/history", range="24h", skill="Farming")
    assert history["total_xp_gained"] == 10_000
    assert all(p["xp_gained"] >= 0 for p in history["points"])
