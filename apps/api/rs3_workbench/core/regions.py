"""What it takes to get to where something is.

The wiki says that a shop is in the Ithell district, that this is a part of Prifddinas, and that
Prifddinas is in Tirannwn. ``docs/region_gates.yaml`` says which of these keep people out. The
closest one that is listed there decides: whoever may enter Prifddinas has got past the way into
Tirannwn, and a place that is listed as open is open, whatever is around it.
"""

import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass, field

from rs3_workbench.core import requirements as req
from rs3_workbench.core.accounts import Account
from rs3_workbench.core.requirements import Need, Requirement, Status
from rs3_workbench.curated import RegionGate
from rs3_workbench.db.knowledge import normalise_name

# What a place can be in, in what, and so on. The wiki has no more than four, and one circle.
MAX_DEPTH = 6


@dataclass(frozen=True)
class Access:
    """Whether an account can get somewhere, as far as it is known."""

    requirements: list[Requirement] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


class Regions:
    """For the length of one connection."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._places: dict[str, sqlite3.Row] | None = None
        self._gates: dict[str, RegionGate] = {
            row["region_key"]: RegionGate.model_validate_json(row["payload_json"])
            for row in conn.execute("SELECT * FROM region_gates")
        }
        self._by_league = {
            normalise_name(gate.league_region): gate
            for gate in self._gates.values()
            if gate.league_region
        }

    def around(self, page: str) -> Iterator[sqlite3.Row]:
        """What the wiki has on this place, then on the one it is in, and so on outwards."""
        seen: set[str] = set()
        key = normalise_name(page)
        while key and key not in seen and len(seen) < MAX_DEPTH:
            seen.add(key)
            row = self._on_record().get(key)
            if row is None:
                return
            yield row
            key = normalise_name(row["parent_page"] or "") if row["is_inside"] else ""

    def _on_record(self) -> dict[str, sqlite3.Row]:
        """All of them at once: one lookup can ask about hundreds, mostly the same few."""
        if self._places is None:
            rows = self._conn.execute("SELECT * FROM locations ORDER BY id DESC")
            # Of several with one name, such as the many kitchens, nobody knows which. The first.
            self._places = {row["location_key"]: row for row in rows}
        return self._places

    def gate(self, page: str | None, league_region: str | None = None) -> RegionGate | None:
        """What keeps people out of there, or says that nothing does. None if it isn't known."""
        if page and (found := self._gates.get(normalise_name(page))):
            return found
        region = league_region
        for place in self.around(page) if page else ():
            inside = place["parent_page"] if place["is_inside"] else None
            if inside and (found := self._gates.get(normalise_name(inside))):
                return found
            region = place["league_region"] or region
        return self._by_league.get(normalise_name(region or ""))

    def is_wilderness(self, page: str | None, league_region: str | None = None) -> bool:
        """Whether players can be attacked there. As with gates, the nearest place that is listed
        decides: Daemonheim is safe, though the wiki has it in the Wilderness.

        Otherwise it is in what it is a part of, or in the region that the wiki gives for it, and
        its own word goes before that of what is around it: only the north of the Edgeville
        Dungeon is in the Wilderness.
        """
        regions = [league_region]
        around = list(self.around(page)) if page else []
        for name in (page, *(row["parent_page"] for row in around if row["is_inside"])):
            key = normalise_name(name or "")
            if gate := self._gates.get(key):
                return gate.is_wilderness
            if "wilderness" in key:
                return True
        regions += [row["league_region"] for row in around]
        # Not "Misthalin,Wilderness", which is for what can be got to from either.
        return normalise_name(next(filter(None, regions), "")) == "wilderness"

    def is_listed_as_safe(self, page: str | None) -> bool:
        """Whether it, or the nearest listed place around it, is one that isn't Wilderness."""
        gate = self.gate(page) if page else None
        return gate is not None and not gate.is_wilderness

    def access(
        self, account: Account, page: str | None, league_region: str | None = None
    ) -> Access:
        gate = self.gate(page, league_region)
        if gate is None:
            return Access()
        found = Access()
        if gate.members and (membership := req.membership(True, account)):
            found.requirements.append(membership)
        stage = "partial" if gate.partial else "completed"
        for title in gate.quests:
            requirement = req.check(Need(kind="quest", name=title, stage=stage), account)
            found.requirements.append(_or_another(requirement, gate, account))
            progress = account.quest(title)
            if gate.partial and progress and progress.status == "STARTED":
                found.notes.append(
                    gate.in_progress or f"{gate.region} opens part of the way through {title}"
                )
        found.requirements.extend(req.skill(s.name, s.level, account) for s in gate.skills)
        return found


def _or_another(requirement: Requirement, gate: RegionGate, account: Account) -> Requirement:
    """The quest that the gate asks for, or whichever other one got this account further."""
    if requirement.status is Status.MET or not gate.or_quests:
        return requirement
    others = [
        req.check(Need(kind="quest", name=title, stage="partial"), account)
        for title in gate.or_quests
    ]
    status = req.best([requirement.status, *(other.status for other in others)])
    names = " or ".join([requirement.label, *gate.or_quests])
    return requirement.model_copy(update={"status": status, "label": names})
