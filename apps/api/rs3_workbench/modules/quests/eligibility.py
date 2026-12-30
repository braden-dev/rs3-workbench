"""Whether a character can do a quest now, and what is in the way if not."""

import sqlite3
from typing import Literal, NamedTuple

from rs3_workbench.adapters.jagex_platform import QuestProgress
from rs3_workbench.adapters.wiki_pages import QuestRequirements
from rs3_workbench.core import requirements as req
from rs3_workbench.core.accounts import AccountContext
from rs3_workbench.core.requirements import Requirement, Status
from rs3_workbench.db.knowledge import quest_ids, quest_key
from rs3_workbench.db.quest_prerequisites import Prerequisites

Source = Literal["jagex", "membership", "guide", "unknown"]
Progress = Literal["COMPLETED", "STARTED", "NOT_STARTED"]

_IRONMAN_PREFIX = "Ironman: "


class Verdict(NamedTuple):
    eligible: bool | None
    source: Source
    locked_reasons: list[str]


class QuestChecks:
    """Match prerequisites to this character once, with current quest IDs taking priority."""

    def __init__(self, conn: sqlite3.Connection, ctx: AccountContext) -> None:
        self.graph = Prerequisites(conn)
        removed = quest_ids(conn).removed
        self.by_id = {
            q.quest_id: q for q in (ctx.account.quests or {}).values() if q.quest_id not in removed
        }
        self.by_name = {quest_key(q.title): q for q in self.by_id.values()}

    def progress(self, title: str) -> QuestProgress | None:
        page = self.graph.page(title)
        quest_id = self.graph.ids.get(page)
        if quest_id is not None and quest_id in self.by_id:
            return self.by_id[quest_id]
        name = self.graph.names.get(page, page)
        return self.by_name.get(quest_key(name)) or self.by_name.get(quest_key(page))

    def direct(self, title: str) -> list[Requirement]:
        checks = []
        for entry in self.graph.direct(title):
            if entry.kind == "misc":
                checks.append(Requirement(kind="other", label=entry.text, status=Status.UNKNOWN))
                continue
            progress = self.progress(entry.target)
            label = self.graph.names.get(entry.target, entry.target)
            partial = entry.kind == "partial_quest"
            status = Status.UNKNOWN
            if partial:
                label = f"Partial completion of {label}"
            if progress and progress.status == "COMPLETED":
                status = Status.MET
            elif progress and not partial:
                status = Status.UNMET
                if progress.status == "STARTED":
                    label += " (in progress)"
            checks.append(Requirement(kind="quest", quest=entry.target, label=label, status=status))
        return checks


def judge(
    ctx: AccountContext,
    *,
    is_members: bool | None,
    progress: Progress | None,
    jagex_says: bool | None,
    needs: QuestRequirements | None,
    prerequisites: list[Requirement],
    separate_prerequisites: bool = False,
) -> Verdict:
    """The most specific thing that is known to be in the way, or else what Jagex says.

    A saved guide goes before Jagex because it says what is missing, and because Jagex doesn't
    count what only ironmen need. Nothing known is no reason to call a quest locked, nor is it
    ready for a free player while nobody knows whether it is for members. ``locked_reasons`` also
    covers a quest that has been started: membership can run out halfway.
    """
    gate = req.membership(is_members, ctx.account)
    if gate and gate.status is Status.UNMET:
        return Verdict(False, "membership", [gate.label])
    if progress != "COMPLETED":
        missing = _missing_skills(ctx, needs) if needs else []
        quests = (
            [check.label for check in prerequisites if check.status is Status.UNMET]
            if progress != "STARTED"
            else []
        )
        if separate_prerequisites:
            missing.extend(f"Needs {quest}" for quest in quests)
        elif quests:
            remaining = len(quests) - 3
            extra = (
                f" + {remaining} more quest{'s' if remaining != 1 else ''}" if remaining > 0 else ""
            )
            missing.append(f"Needs {', '.join(quests[:3])}{extra}")
        if missing:
            return Verdict(False, "guide", missing)
    if jagex_says is None:
        return Verdict(None, "unknown", [])
    if progress == "NOT_STARTED" and not jagex_says:
        return Verdict(False, "jagex", ["Missing prerequisite quests or skills"])
    if gate:
        return Verdict(None, "unknown", [])
    return Verdict(jagex_says, "jagex", [])


def skill_checks(
    ctx: AccountContext, needs: QuestRequirements
) -> tuple[list[Requirement], list[str]]:
    """The skills this kind of account needs, and the remaining requirements verbatim."""
    checks: list[Requirement] = []
    notes = [n for n in needs.other if ctx.policy.is_ironman or not n.startswith(_IRONMAN_PREFIX)]
    for need in needs.skills:
        if need.ironman_only and not ctx.policy.is_ironman:
            continue
        check = req.skill(need.skill, need.level, ctx.account)
        # "38 Cooking, or …": the text after the level names other ways to qualify.
        prefix = f"{_IRONMAN_PREFIX if need.ironman_only else ''}{need.level} {need.skill}"
        if alternative := next((n for n in notes if n.startswith(prefix)), None):
            notes.remove(alternative)
            status = Status.MET if check.status is Status.MET else Status.UNKNOWN
            check = check.model_copy(update={"label": alternative, "status": status})
        checks.append(check)
    return checks, notes


def _missing_skills(ctx: AccountContext, needs: QuestRequirements) -> list[str]:
    checks, _ = skill_checks(ctx, needs)
    highest: dict[str, int] = {}
    for check in checks:
        if check.status is Status.UNMET and check.skill and check.level:
            highest[check.skill] = max(check.level, highest.get(check.skill, 0))
    return [
        f"Needs {level} {skill} (have {ctx.account.skill_level(skill)})"
        for skill, level in highest.items()
    ]
