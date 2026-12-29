"""Three-valued requirement checks. "We don't know" is an answer, not a failure."""

import re
from collections.abc import Iterable
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel

from rs3_workbench.core.accounts import Account
from rs3_workbench.db.knowledge import quest_key


class Status(StrEnum):
    MET = "met"
    UNKNOWN = "unknown"
    UNMET = "unmet"


RequirementKind = Literal["membership", "skill", "quest", "quest_started", "manual", "other"]


class Requirement(BaseModel):
    kind: RequirementKind
    label: str
    status: Status
    skill: str | None = None
    level: int | None = None
    # The quest it is about, whichever part of it is needed.
    quest: str | None = None
    # For manual unlocks: the key under which the player can record the answer.
    unlock_key: str | None = None
    boostable: bool = False


_SEVERITY = {Status.MET: 0, Status.UNKNOWN: 1, Status.UNMET: 2}


def worst(statuses: Iterable[Status]) -> Status:
    """All must hold: one unmet fails the set, otherwise one unknown leaves it open."""
    return max(statuses, key=_SEVERITY.__getitem__, default=Status.MET)


def best(statuses: Iterable[Status]) -> Status:
    """Any will do."""
    return min(statuses, key=_SEVERITY.__getitem__, default=Status.UNKNOWN)


def membership(needed: bool | None, account: Account) -> Requirement | None:
    """``needed=None`` means the wiki doesn't say, which only matters to free players."""
    if needed is False or account.is_members:
        return None
    status = Status.UNKNOWN if needed is None else Status.UNMET
    label = "Members only" if needed else "Members only? (wiki does not say)"
    return Requirement(kind="membership", label=label, status=status)


def skill(name: str, level: int, account: Account, *, boostable: bool = False) -> Requirement:
    current = account.skill_level(name)
    if level <= 1 or (current is not None and current >= level):
        status = Status.MET
    else:
        status = Status.UNKNOWN if current is None else Status.UNMET
    return Requirement(
        kind="skill",
        label=f"{level} {name}",
        status=status,
        skill=name,
        level=level,
        boostable=boostable,
    )


def quest(title: str, account: Account, *, started_is_enough: bool = False) -> Requirement:
    progress = account.quest(title)
    if progress is None:
        status = Status.UNKNOWN
    elif progress.status == "COMPLETED" or (started_is_enough and progress.status == "STARTED"):
        status = Status.MET
    else:
        status = Status.UNMET
    return Requirement(
        kind="quest_started" if started_is_enough else "quest",
        label=f"{'Started' if started_is_enough else 'Completed'}: {title}",
        status=status,
        quest=title,
    )


class Need(BaseModel):
    """What the wiki asks of anybody. ``check`` says whether a certain account has it."""

    kind: Literal["quest", "skill", "other"]
    # Of the quest or the skill, or for ``other`` all of it in the wiki's words.
    name: str
    level: int = 1
    # "partial" is for quests that open something at a point on the way, which nobody but the
    # player can tell. "during" is for what is closed again once the quest is done.
    stage: Literal["completed", "partial", "started", "during"] = "completed"

    @property
    def text(self) -> str:
        if self.kind == "skill":
            return f"{self.level} {self.name}"
        return _STAGES.get(self.stage, "") + self.name


_STAGES = {"partial": "Partial completion of ", "started": "Started: ", "during": "During "}


def check(need: Need, account: Account) -> Requirement:
    if need.kind == "skill":
        return skill(need.name, need.level, account)
    if need.kind == "other":
        return Requirement(kind="other", label=need.name, status=Status.UNKNOWN)
    if need.stage in ("completed", "started"):
        return quest(need.name, account, started_is_enough=need.stage == "started")
    progress = account.quest(need.name)
    if progress is None or progress.status == "STARTED":
        status = Status.UNKNOWN
    elif progress.status == "COMPLETED":
        status = Status.UNMET if need.stage == "during" else Status.MET
    else:
        status = Status.UNMET
    return Requirement(kind="quest", label=need.text, status=status, quest=need.name)


def without_repeats(requirements: Iterable[Requirement]) -> list[Requirement]:
    """Each quest and skill once, by the strictest that is asked of it."""
    found: dict[tuple[str, str], Requirement] = {}
    for requirement in requirements:
        name = requirement.quest or requirement.skill
        key = ("named", quest_key(name)) if name else (requirement.kind, requirement.label)
        if requirement.kind == "membership":
            key = ("membership", "")
        held = found.get(key)
        if held is None or _strictness(requirement) > _strictness(held):
            found[key] = requirement
    return list(found.values())


def _strictness(requirement: Requirement) -> tuple[int, int]:
    return _SEVERITY[requirement.status], requirement.level or 0


def manual_unlock(key: str, label: str, account: Account) -> Requirement:
    recorded = account.unlocks.get(key)
    status = Status.UNKNOWN if recorded is None else (Status.MET if recorded else Status.UNMET)
    return Requirement(kind="manual", label=label, status=status, unlock_key=key)


_QUEST_LINK = re.compile(r"\[\[([^\]|]+)(?:\|[^\]]*)?\]\]")


def recipe_quest(text: str, account: Account) -> list[Requirement]:
    """Interpret a recipe's free-text quest field, e.g. ``Partial completion of [[X]]``."""
    if not text.strip():
        return []
    linked = [title.strip() for title in _QUEST_LINK.findall(text)]
    plain = _QUEST_LINK.sub(lambda m: m[1], text).strip()
    if len(linked) != 1:
        return [Requirement(kind="other", label=plain, status=Status.UNKNOWN)]
    requirement = quest(linked[0], account)
    partial = re.search(r"\b(partial|start|during)", text, re.IGNORECASE) is not None
    if partial:
        # Having started says nothing about being far enough in; not having started does.
        progress = account.quest(linked[0])
        started = progress is not None and progress.status == "STARTED"
        requirement = requirement.model_copy(
            update={"status": Status.UNKNOWN if started else requirement.status}
        )
    return [requirement.model_copy(update={"label": plain})]
