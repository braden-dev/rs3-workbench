"""Game clocks. Everything runs on UTC, so these are pure functions of the time."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

Cadence = Literal["daily", "weekly"]

DAY = timedelta(days=1)
_WEDNESDAY = 2


def next_daily_reset(now: datetime) -> datetime:
    return _midnight(now) + DAY


def next_weekly_reset(now: datetime) -> datetime:
    """Weekly content resets as Tuesday turns to Wednesday."""
    days = (_WEDNESDAY - now.astimezone(UTC).weekday()) % 7 or 7
    return _midnight(now) + days * DAY


def next_reset(cadence: Cadence, now: datetime) -> datetime:
    return next_daily_reset(now) if cadence == "daily" else next_weekly_reset(now)


def reset_key(cadence: Cadence, now: datetime) -> str:
    """``YYYY-MM-DD`` or ``YYYY-Www``: constant between resets, different across them."""
    now = now.astimezone(UTC)
    if cadence == "daily":
        return now.strftime("%Y-%m-%d")
    # ISO weeks turn over on Monday; two days back, that lands on the Wednesday reset.
    year, week, _ = (now - 2 * DAY).isocalendar()
    return f"{year}-W{week:02d}"


def _midnight(now: datetime) -> datetime:
    return now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)


@dataclass(frozen=True)
class RecurringEvent:
    """Something that starts every ``every``, ``offset`` after midnight UTC."""

    id: str
    title: str
    every: timedelta
    offset: timedelta
    detail: str
    page: str
    allows_ironman: bool = True
    # Set when the game dropped the schedule, with what replaced it.
    ended_at: datetime | None = None
    after_end: Literal["retired", "on_demand"] = "retired"
    end_note: str = ""

    def has_ended(self, now: datetime) -> bool:
        return self.ended_at is not None and now >= self.ended_at

    def next_start(self, now: datetime) -> datetime | None:
        """The first start strictly after ``now``, or None if there will be no more."""
        first = _midnight(now) + self.offset
        elapsed = (now - first) // self.every  # floors, so also right before the first start
        upcoming = first + (elapsed + 1) * self.every
        if self.ended_at is not None and upcoming >= self.ended_at:
            return None
        return upcoming


HOUR = timedelta(hours=1)
# The Dailyscape Overhaul update.
_OVERHAUL = datetime(2026, 3, 16, tzinfo=UTC)

EVENTS = (
    RecurringEvent(
        id="big_chinchompa",
        title="Big Chinchompa",
        every=HOUR,
        offset=timedelta(minutes=30),
        detail="Hunter D&D. The portal opens at half past every hour.",
        page="Big Chinchompa",
    ),
    RecurringEvent(
        id="sinkholes",
        title="Sinkholes",
        every=HOUR,
        offset=timedelta(minutes=30),
        detail="Dungeoneering D&D. Appears at half past every hour.",
        page="Sinkhole",
    ),
    RecurringEvent(
        id="supply_run",
        title="Supply Run",
        every=12 * HOUR,
        offset=timedelta(minutes=5),
        detail="Starts at 00:05 and 12:05 UTC.",
        page="Supply run",
        allows_ironman=False,
    ),
    RecurringEvent(
        id="wilderness_flash_events",
        title="Wilderness Flash Event",
        every=HOUR,
        offset=timedelta(0),
        detail="Started at the top of every hour.",
        page="Wilderness Flash Events",
        ended_at=_OVERHAUL,
        end_note="Removed from the game on 16 March 2026.",
    ),
    RecurringEvent(
        id="guthixian_cache",
        title="Guthixian Cache",
        every=HOUR,
        offset=timedelta(0),
        detail="Opened at the top of every hour.",
        page="Guthixian Cache",
        ended_at=_OVERHAUL,
        after_end="on_demand",
        end_note="No longer hourly: opens once players have deposited 800 memories.",
    ),
)
