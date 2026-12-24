"""World Pulse: what is happening in the game right now, for this kind of account."""

from datetime import datetime, timedelta

from rs3_workbench.adapters.weird_gloop import VoiceOfSeren
from rs3_workbench.adapters.wiki_pages import wiki_url
from rs3_workbench.clock import iso
from rs3_workbench.core.policy import AccountPolicy
from rs3_workbench.modules.base import PulseCard
from rs3_workbench.modules.routines.schedules import (
    EVENTS,
    RecurringEvent,
    next_daily_reset,
    next_weekly_reset,
)


def pulse_cards(
    policy: AccountPolicy, now: datetime, voice: VoiceOfSeren | None
) -> list[PulseCard]:
    cards = [
        PulseCard(
            id="daily_reset",
            title="Daily reset",
            state="countdown",
            changes_at=iso(next_daily_reset(now)),
        ),
        PulseCard(
            id="weekly_reset",
            title="Weekly reset",
            state="countdown",
            changes_at=iso(next_weekly_reset(now)),
        ),
    ]
    if not policy.is_members:
        return cards  # everything below is members' content
    cards.insert(0, _voice_card(voice, now))
    cards += [
        _event_card(event, now) for event in EVENTS if event.allows_ironman or not policy.is_ironman
    ]
    return cards


def _voice_card(voice: VoiceOfSeren | None, now: datetime) -> PulseCard:
    hour = now.replace(minute=0, second=0, microsecond=0)
    return PulseCard(
        id="voice_of_seren",
        title="Voice of Seren",
        state="live" if voice else "unavailable",
        value=" & ".join(voice.districts) if voice else "Not reported yet",
        detail="Prifddinas districts with the Voice active this hour",
        changes_at=iso(hour + timedelta(hours=1)),
        url=wiki_url("Voice of Seren"),
    )


def _event_card(event: RecurringEvent, now: datetime) -> PulseCard:
    upcoming = event.next_start(now)
    if event.has_ended(now) or upcoming is None:
        value = "Removed" if event.after_end == "retired" else "On demand"
        return PulseCard(
            id=event.id,
            title=event.title,
            state=event.after_end,
            value=value,
            detail=event.end_note,
            url=wiki_url(event.page),
        )
    return PulseCard(
        id=event.id,
        title=event.title,
        state="countdown",
        detail=event.detail,
        changes_at=iso(upcoming),
        url=wiki_url(event.page),
    )
