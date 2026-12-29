"""Which quests give experience in a skill, and which of them a character can do now."""

import re
import sqlite3
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Literal

from rs3_workbench.adapters.wiki_catalogues import ANY_SKILL, COMBAT
from rs3_workbench.core.skills import ELITE_SKILLS, FREE_SKILLS, SKILLS, canonical_skill
from rs3_workbench.db.knowledge import get_state, quest_key
from rs3_workbench.modules.quests.catalogue import QuestSummary

# What a "combat lamp" can go on if the wiki doesn't list the choice.
COMBAT_SKILLS = frozenset(
    {"Attack", "Strength", "Defence", "Constitution", "Ranged", "Magic", "Necromancy"}
)
_SKILL = "|".join([*SKILLS, "Hitpoints", "Defense", "Runecraft"])
_ANY_NAMED = re.compile(rf"\b(?:{'|'.join(SKILLS)})\b")
# What a lamp can't go on: "any combat skill (including Prayer, but excluding Necromancy)".
_KIND = r"(?:non-?combat|combat|elite|members'?|free-to-play|f2p)\s+(?:skills?|ones?)"
_ONE = rf"(?:(?:the|in|on|for|skills?|either|both)\s+)*(?:{_SKILL}|{_KIND})\b(?:\s+skill\b)?"
_SEVERAL = rf"{_ONE}(?:(?:\s*[,/&]\s*|\s+)(?:(?:and|or|nor)\s+)?{_ONE})*"
_EXCLUDED = re.compile(
    r"\b(?:exclud(?:ing|es?)|except(?:ing|ions?)?|other\s+than|apart\s+from|aside\s+from|besides"
    r"|barring|without|but(?:\s+not)?|not|nor|cannot|can't|doesn't|isn't)\s*:?\s+"
    # "not including", "but excluding", "cannot be used on", "with the exception of"
    r"(?:(?:of|for|from|be|include|includes|including|excluding|usable|used|use|applied|apply"
    r"|spent|put|valid|available|work|to|into)\s+)*"
    rf"(?P<named>{_SEVERAL})"
    rf"|\b(?P<named_first>{_SEVERAL})\s+(?:(?:is|are|being)\s+)?"
    r"(?:excluded|(?:not|cannot|can't)\s+(?:be\s+)?(?:allowed|chosen|eligible|included|usable|used))\b",
    re.IGNORECASE,
)
_NAMED_AS_WELL = re.compile(r"\b(?:including|includes|as\s+well\s+as|plus)\b", re.IGNORECASE)
_KINDS = {
    "non": frozenset(SKILLS) - COMBAT_SKILLS,
    "com": COMBAT_SKILLS,
    "eli": ELITE_SKILLS,
    "mem": frozenset(SKILLS) - FREE_SKILLS,
    "fre": FREE_SKILLS,
    "f2p": FREE_SKILLS,
}
_ANY_KIND = re.compile(
    r"\b(?P<kind>non-?combat|free-to-play|f2p|non-?elite|non-?members)\s+skills?\b", re.IGNORECASE
)
# "139,600 experience in total;": what the lines below it add up to, and not one more reward.
# Several lamps "for a total of 3,000 experience" are one, and so is what can go on any skill.
_IS_SUM = re.compile(r"\btotal\b", re.IGNORECASE)
_IS_GIVEN = re.compile(
    r"\b(?:lamps?|tomes?|books?|journals?|any|choice|choose|chosen|a\s+(?:[\w-]+\s+)?skill)\b",
    re.IGNORECASE,
)
# "2,500 experience each in any skill, or 1,250 experience when used on an elite skill", "25,000 in
# any non-elite skill (12,500 if elite)", "elite skills get 1,250": less than what others get.
_NON_ELITE = re.compile(r"\bnon[- ]?elite\b", re.IGNORECASE)
_ELITE = re.compile(r"\belite\b", re.IGNORECASE)
_ELITE_RATE = re.compile(
    r"(?<![\d.,])(?P<before>\d[\d,]*(?:\.\d+)?)\s+(?:(?:bonus|experience|xp|each|when|if|used|for|on"
    r"|in|to|with|an?|any|is|it|the|chosen|skill)\s+)*elite\b"
    r"|\belite(?:\s+(?:skills?|ones?|only|just|gets?|gives?|receives?|yields?|earns?))*\s*[:(]?\s*"
    r"(?P<after>\d[\d,]*(?:\.\d+)?)\s+(?:bonus\s+)?(?:experience|xp)\b",
    re.IGNORECASE,
)
_ELITE_TOO = re.compile(
    r"\b(?:including|even|also|and|or)\s+(?:(?:an?|any|the)\s+)?elite\b"
    r"(?!.*\b(?:half|halved|reduced|lower|less)\b)",
    re.IGNORECASE | re.DOTALL,
)


@dataclass(frozen=True)
class XpAmount:
    # The skill asked for, or "Combat" or "Any" if the player may put it into that one.
    skill: str
    xp: float
    is_lamp: bool
    # The wiki's line about it, with what a lamp may be used on.
    note: str


# By the quest's page, and again by its quest_key().
_Amounts = defaultdict[tuple[Literal["page", "key"], str], list[XpAmount]]


@dataclass
class QuestXp:
    quest: QuestSummary
    # The largest first. Not added up, as some are a choice and others come after the quest.
    amounts: list[XpAmount] = field(default_factory=list)

    @property
    def most(self) -> float:
        return self.amounts[0].xp


@dataclass(frozen=True)
class XpQuests:
    """In the order to do them in: what can be done now, then by how much it gives."""

    direct: list[QuestXp]
    # Those that leave the choice of skill to the player.
    by_choice: list[QuestXp]
    # None of the rewards have been downloaded, so finding nothing means nothing.
    is_missing: bool


def quests_with_xp(
    conn: sqlite3.Connection,
    quests: Iterable[QuestSummary],
    skill: str,
    *,
    direct_only: bool = False,
) -> XpQuests:
    """Of ``quests``, which come from the catalogue: the wiki also has rewards for events and for
    quests that were removed."""
    direct: _Amounts = defaultdict(list)
    by_choice: _Amounts = defaultdict(list)
    # An overview of all skills only needs fixed rewards. Avoid checking every choice
    # lamp against every skill when it cannot affect those totals.
    rows = (
        conn.execute(
            "SELECT * FROM quest_xp_rewards WHERE skill = ? ORDER BY xp DESC, id", (skill,)
        )
        if direct_only
        else conn.execute(
            "SELECT * FROM quest_xp_rewards WHERE skill IN (?, ?, ?) ORDER BY xp DESC, id",
            (skill, COMBAT, ANY_SKILL),
        )
    )
    for row in rows:
        amount = XpAmount(row["skill"], row["xp"], bool(row["is_lamp"]), row["notes"] or "")
        if amount := amount_for(amount, skill):
            found = by_choice if amount.skill == ANY_SKILL else direct
            found["page", row["page_name"].casefold()].append(amount)
            found["key", row["quest_key"]].append(amount)
    state = get_state(conn, "bucket:quest_rewards") or {}
    known = list(quests)
    return XpQuests(
        direct=_in_order(known, direct),
        by_choice=_in_order(known, by_choice) if by_choice else [],
        is_missing=state.get("coverage", "missing") == "missing",
    )


def amount_for(amount: XpAmount, skill: str) -> XpAmount | None:
    """As much of it as this skill gets, as elite ones may get less. None if it can't go on this
    skill, or if the wiki doesn't make clear how much that would be."""
    if amount.skill == skill:
        return amount
    note = _NON_ELITE.sub(" ", amount.note)
    if skill in ELITE_SKILLS and _ELITE.search(_EXCLUDED.sub(" ", note)):
        rates = {match["before"] or match["after"] for match in _ELITE_RATE.finditer(note)}
        if len(rates) == 1:
            amount = replace(amount, xp=float(rates.pop().replace(",", "")))
            # Whatever the first rate is for, there is one for this skill.
            return amount if can_go_on(replace(amount, note=note), skill) else None
        if rates or not _ELITE_TOO.search(note):
            return None
    return amount if can_go_on(amount, skill) else None


def can_go_on(amount: XpAmount, skill: str) -> bool:
    """Whether the player may put it into this skill, by all that the wiki says of it."""
    note = amount.note.replace("\N{RIGHT SINGLE QUOTATION MARK}", "'")
    if not amount.is_lamp and _IS_SUM.search(note) and not _IS_GIVEN.search(note):
        return False
    for match in _EXCLUDED.finditer(note):
        if skill in _skills_in(match["named"] or match["named_first"]):
            return False
    allowed = _EXCLUDED.sub(" ", note)
    named = set(_ANY_NAMED.findall(allowed))
    is_of_kind = amount.skill == ANY_SKILL or skill in COMBAT_SKILLS
    if kind := _ANY_KIND.search(allowed):
        is_of_kind = skill in _of_kind(kind["kind"])
    if _NAMED_AS_WELL.search(allowed):
        return is_of_kind or skill in named
    return skill in named if len(named) > 1 else is_of_kind


def _skills_in(words: str) -> frozenset[str]:
    """Those that are named, and all of a kind that is."""
    named = {canonical_skill(name) for name in re.findall(rf"(?i)\b(?:{_SKILL})\b", words)}
    kinds = [_KINDS[kind.lower()[:3]] for kind in re.findall(rf"(?i)\b{_KIND}", words)]
    return frozenset(filter(None, named)).union(*kinds)


def _of_kind(kind: str) -> frozenset[str]:
    kind = kind.lower()
    if kind.endswith("elite"):
        return frozenset(SKILLS) - ELITE_SKILLS
    return FREE_SKILLS if kind.endswith("members") else _KINDS[kind[:3]]


def _in_order(quests: list[QuestSummary], amounts: _Amounts) -> list[QuestXp]:
    found = []
    for quest in quests:
        # Two quests can share a key, "X" and "X (miniquest)", but not a page.
        given = amounts.get(("page", quest.page.casefold()))
        given = given or amounts.get(("key", quest_key(quest.page)))
        if given:
            largest_first = sorted(dict.fromkeys(given), key=lambda amount: -amount.xp)
            found.append(QuestXp(quest, largest_first))
    return sorted(found, key=lambda one: (_readiness(one.quest), -one.most, one.quest.name))


def _readiness(quest: QuestSummary) -> int:
    if quest.progress == "COMPLETED":
        return 3
    if quest.locked_reasons or quest.eligible is False:
        return 2
    return 0 if quest.progress == "STARTED" or quest.eligible else 1
