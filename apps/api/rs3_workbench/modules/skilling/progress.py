"""Training guides, milestones and the quest rewards for one character."""

import sqlite3
from typing import Literal

from pydantic import Field

from rs3_workbench.adapters.wiki_pages import wiki_url
from rs3_workbench.core import requirements as req
from rs3_workbench.core.accounts import AccountContext
from rs3_workbench.core.skills import FREE_SKILLS
from rs3_workbench.core.view import View
from rs3_workbench.curated import SkillingUnlock
from rs3_workbench.db.knowledge import quest_key
from rs3_workbench.modules.quests.catalogue import QuestSummary
from rs3_workbench.modules.quests.xp import quests_with_xp


class Guide(View):
    label: str
    page: str
    url: str


def guides(skill: str, ctx: AccountContext) -> list[Guide]:
    # The wiki groups melee, but not Defence training. Four skills lack Ironman subpages.
    melee = skill in {"Attack", "Strength", "Defence"}
    iron = "Ironman Mode/Guide"
    dedicated = skill not in {"Agility", "Hunter", "Constitution", "Dungeoneering"}
    if dedicated:
        iron += "/" + ("Melee" if melee else skill)
    pages = []
    if skill in {"Defence", "Necromancy"}:
        pages.append(("General", f"{skill} training"))
    elif skill in FREE_SKILLS:
        topic = "melee" if melee else skill
        pages.extend(
            [("P2P", f"Pay-to-play {topic} training"), ("F2P", f"Free-to-play {topic} training")]
        )
        if not ctx.account.is_members:
            pages.reverse()
    else:
        pages.append(("P2P", f"{skill} training"))
    if ctx.policy.is_ironman:
        pages.insert(0, ("Ironman" if dedicated else "Ironman basics", iron))
    elif dedicated:
        pages.append(("Ironman", iron))
    pages.append(("Overview", skill))
    return [Guide(label=label, page=page, url=wiki_url(page)) for label, page in pages]


class Milestone(View):
    title: str
    wiki_page: str
    url: str
    why: str
    status: Literal["close", "unlocked", "later"]
    missing: list[str]
    ironman_priority: bool
    unlock_key: str | None
    unlock_state: Literal["yes", "no", "unknown"]


def quests_by_name(catalogue: list[QuestSummary]) -> dict[str, QuestSummary]:
    """Resolve the curated names once for all skills on the overview."""
    return {quest_key(title): q for q in catalogue for title in (q.name, q.page)}


def milestones(
    skill: str, ctx: AccountContext, unlocks: list[SkillingUnlock], by_name: dict[str, QuestSummary]
) -> list[Milestone]:
    account = ctx.account
    results = []
    for unlock in unlocks:
        if unlock.skill != skill:
            continue
        levels = dict(unlock.skills)
        if unlock.level_req:
            levels[skill] = unlock.level_req
        missing = []
        gap = 0
        known_levels = True
        for name, level in levels.items():
            current = account.skill_level(name)
            if current is None or current < level:
                missing.append(
                    f"{level} {name}" + (" (unsynced)" if current is None else f" (have {current})")
                )
                if current is None:
                    known_levels = False
                else:
                    gap += level - current
        other = []
        for title in unlock.quest_req:
            quest = by_name.get(quest_key(title))
            if quest and quest.progress == "COMPLETED":
                continue
            check = req.quest(title, account)
            if not quest and check.status is req.Status.MET:
                continue
            reasons = quest.locked_reasons if quest and quest.eligibility_source != "jagex" else []
            other.append(check.label + (f" ({', '.join(reasons)})" if reasons else ""))
        if membership := req.membership(unlock.members_only, account):
            other.append(membership.label)
        answer = account.unlocks.get(unlock.unlock_key) if unlock.unlock_key else None
        if answer is not True:
            other.extend(unlock.other_req)
        missing.extend(other)
        results.append(
            Milestone(
                title=unlock.title,
                wiki_page=unlock.wiki_page,
                url=wiki_url(unlock.wiki_page),
                why=unlock.why,
                missing=missing,
                ironman_priority=unlock.ironman_priority,
                unlock_key=unlock.unlock_key,
                unlock_state="unknown" if answer is None else "yes" if answer else "no",
                status="unlocked"
                if not missing
                else "close"
                if known_levels and gap <= 15 and len(other) <= 2
                else "later",
            )
        )
    if ctx.policy.is_ironman:
        results.sort(key=lambda entry: not entry.ironman_priority)
    return results


class QuestReward(View):
    quest: str
    page: str
    url: str
    xp: float
    is_lamp: bool
    note: str
    status: Literal["started", "ready", "locked"]
    missing_requirements: list[str]


class SkillRewards(View):
    ready_now: list[QuestReward] = Field(default_factory=list)
    close_to_unlock: list[QuestReward] = Field(default_factory=list)
    more_locked: list[QuestReward] = Field(default_factory=list)
    choice_lamps: list[QuestReward] = Field(default_factory=list)
    is_missing: bool


def rewards(
    conn: sqlite3.Connection,
    catalogue: list[QuestSummary],
    skill: str,
    *,
    direct_only: bool = False,
) -> SkillRewards:
    xp = quests_with_xp(conn, catalogue, skill, direct_only=direct_only)
    result = SkillRewards(is_missing=xp.is_missing)
    for entry in [*xp.direct, *xp.by_choice]:
        quest = entry.quest
        if quest.progress == "COMPLETED":
            continue
        if quest.locked_reasons:
            status = "locked"
        elif quest.progress == "STARTED":
            status = "started"
        elif quest.eligible:
            status = "ready"
        else:
            # No positive verdict, for example before a character has synced.
            continue
        # One row per quest and category. The wiki can describe the same reward several
        # ways, so keep the largest, never sum alternatives. Combat is also a choice.
        for choice in (False, True):
            if choice and status == "locked":
                continue
            amount = next((a for a in entry.amounts if (a.skill != skill) == choice), None)
            if not amount:
                continue
            target = (
                result.choice_lamps
                if choice
                else result.close_to_unlock
                if status == "locked"
                else result.ready_now
            )
            target.append(
                QuestReward(
                    quest=quest.name,
                    page=quest.page,
                    url=wiki_url(quest.page),
                    xp=amount.xp,
                    is_lamp=amount.is_lamp,
                    status=status,
                    note=amount.note,
                    missing_requirements=quest.locked_reasons,
                )
            )
    result.ready_now.sort(key=lambda reward: -reward.xp)
    result.choice_lamps.sort(key=lambda reward: -reward.xp)
    # Cap the nearby list, but surface the most rewarding distant quests right after it.
    result.close_to_unlock.sort(key=lambda reward: (len(reward.missing_requirements), -reward.xp))
    result.more_locked = sorted(result.close_to_unlock[12:], key=lambda reward: -reward.xp)
    del result.close_to_unlock[12:]
    return result
