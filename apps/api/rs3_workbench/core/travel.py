"""Which teleports get this account near a place, and does it have them?"""

from typing import Literal

from pydantic import BaseModel

from rs3_workbench.adapters.wiki_pages import wiki_url
from rs3_workbench.core import requirements as req
from rs3_workbench.core.accounts import Account
from rs3_workbench.core.requirements import Requirement, Status
from rs3_workbench.curated import Teleport, UnlockRequirement
from rs3_workbench.db.connection import Database
from rs3_workbench.db.knowledge import normalise_name

Availability = Literal["available", "unknown", "locked"]

_AVAILABILITY: dict[Status, Availability] = {
    Status.MET: "available",
    Status.UNKNOWN: "unknown",
    Status.UNMET: "locked",
}
_ORDER: dict[Availability, int] = {"available": 0, "unknown": 1, "locked": 2}


class TravelOption(BaseModel):
    id: str
    name: str
    kind: str
    destination: str
    areas: list[str]
    tags: list[str]
    notes: str
    url: str
    availability: Availability
    requirements: list[Requirement]
    matched_on: str


class TravelResolver:
    def __init__(self, knowledge: Database) -> None:
        self._db = knowledge

    def search(self, query: str, account: Account, limit: int = 12) -> list[TravelOption]:
        """Teleports whose area, alias, name or tag matches what was typed. If none does, those
        for the places it mentions: nothing goes to "Falador west mine", but plenty to Falador."""
        wanted = normalise_name(query)
        scored = []
        for teleport in self._teleports():
            if (hit := _match_query(teleport, wanted)) is not None:
                scored.append((hit[0], _option(teleport, account, hit[1])))
        return _ranked(scored, limit) or self.for_text(query, account, limit)

    def for_text(self, text: str, account: Account, limit: int = 6) -> list[TravelOption]:
        """Teleports for places *mentioned* in a sentence, such as a quest step."""
        haystack = f" {normalise_name(text)} "
        scored = []
        for teleport in self._teleports():
            mentioned = [
                (position, area)
                for position, area in enumerate(teleport.areas)
                if f" {normalise_name(area)} " in haystack
            ]
            if mentioned:
                # A longer place name is a more specific mention than "Falador".
                position, area = min(mentioned, key=lambda m: (-len(m[1]), m[0]))
                scored.append((position - len(area) / 100, _option(teleport, account, area)))
        return _ranked(scored, limit)

    def _teleports(self) -> list[Teleport]:
        with self._db.read() as conn:
            rows = conn.execute("SELECT payload_json FROM teleports ORDER BY sort_order")
            return [Teleport.model_validate_json(row["payload_json"]) for row in rows]


def _ranked(scored: list[tuple[float, TravelOption]], limit: int) -> list[TravelOption]:
    # Availability leads: a route you have beats a better one you'd need to unlock.
    scored.sort(key=lambda pair: (_ORDER[pair[1].availability], pair[0]))
    return [option for _, option in scored[:limit]]


def _match_query(teleport: Teleport, wanted: str) -> tuple[float, str] | None:
    if not wanted:
        return None
    for position, area in enumerate(teleport.areas):
        if normalise_name(area) == wanted:
            return position, area
    candidates = [
        (10, teleport.aliases),
        (20, teleport.areas),
        (30, [teleport.name, teleport.destination]),
        (40, teleport.tags),
    ]
    for score, texts in candidates:
        for text in texts:
            if f" {wanted}" in f" {normalise_name(text)}":
                return score, text
    return None


def _option(teleport: Teleport, account: Account, matched_on: str) -> TravelOption:
    membership = req.membership(teleport.is_members, account)
    checks = [
        *([membership] if membership else []),
        *(_check(requirement, account) for requirement in teleport.unlock_requirements),
    ]
    return TravelOption(
        **teleport.model_dump(
            include={"id", "name", "kind", "destination", "areas", "tags", "notes"}
        ),
        url=wiki_url(teleport.page),
        availability=_AVAILABILITY[req.worst(check.status for check in checks)],
        requirements=checks,
        matched_on=matched_on,
    )


def _check(requirement: UnlockRequirement, account: Account) -> Requirement:
    if requirement.quest:
        return req.quest(requirement.quest, account)
    if requirement.quest_started:
        return req.quest(requirement.quest_started, account, started_is_enough=True)
    if requirement.skill:
        return req.skill(requirement.skill, requirement.level or 1, account)
    key = requirement.manual or ""
    return req.manual_unlock(key, requirement.label or key, account)
