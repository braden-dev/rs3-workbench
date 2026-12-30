"""Checking a model's figures against the evidence it cites.

A price or level the model made up looks exactly like one it read. So every number in an answer
must appear in a card that the sentence cites, measuring the same thing: 14 gp doesn't support
"14 ore", nor do 14 bars. A sentence that fails, or that cites a card there isn't, is left out.
This errs towards leaving things out: the evidence cards are always shown and hold every figure
that is actually known.

Numbers that measure nothing are no figures: "the first time", "the one in Varrock", "two ways to
get there". That goes for ways and the like alone: "the 2 runite ore method" is about ore. Nor is
the number of a choice, as in "option 4", a quantity. Whoever asks about "#1" may be told about
"#1".

Two figures say more than how many. A distance may come with the way to go, and experience with
the skill and the quest that it is from. Those must be right too: one quest's 24,000 Farming XP
is no evidence for another's.
"""

import html
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, replace
from fractions import Fraction
from typing import Literal

from rs3_workbench.core.skills import SKILLS, canonical_skill
from rs3_workbench.llm.tool_registry import EvidenceCard, PlanFacts

Kind = Literal["plain", "label", "coins", "level", "percent", "odds", "vague"]
LevelRole = Literal["required", "current"]

PARTLY_WITHHELD = (
    "Parts of the AI's answer didn't match the evidence and were left out. "
    "The cards below have the figures on record."
)
# Without a full stop, like every other reason for having no answer.
FULLY_WITHHELD = "The AI's answer didn't match the evidence, so it isn't shown"


@dataclass(frozen=True)
class Claim:
    value: Fraction
    kind: Kind
    # For levels: the skill, when one is named beside the number.
    skill: str | None = None
    # For plain numbers: what is being counted, such as ("runite", "ore"). Empty if unsaid.
    things: tuple[str, ...] = ()
    # How far off a rounded figure such as "1.2m" may be.
    tolerance: Fraction = Fraction(0)
    # In a fact: words that may be added to ``things``, as it says where or of what they are.
    where: frozenset[str] = frozenset()
    # For distances: which way, as in "nw". None if unsaid.
    heading: str | None = None
    # For experience: the quests that it may be from, by ``_name_key``. Empty if unsaid.
    quests: frozenset[str] = frozenset()
    # And in an answer, the skills that its sentence speaks of.
    skills: frozenset[str] = frozenset()
    # And whether it says so of each of those quests, not of all of them together.
    is_of_each: bool = False
    # A bare "40-70" must match both endpoints of the same recorded level range.
    bounds: tuple[Fraction, Fraction] | None = None
    role: LevelRole | None = None

    @property
    def is_bare(self) -> bool:
        """Whether nothing says what it measures. It may be the number of a choice, "(4)"."""
        return self.kind == "label" or (self.kind == "plain" and not self.things)

    def is_backed_by_any(self, facts: list["Claim"]) -> bool:
        if not self.is_of_each:
            return any(self.is_backed_by(fact) for fact in facts)
        apart = [replace(self, quests=frozenset({quest})) for quest in self.quests]
        return all(any(claim.is_backed_by(fact) for fact in facts) for claim in apart)

    def is_backed_by(self, fact: "Claim") -> bool:
        if self.bounds and self.is_bare:
            return self.bounds == fact.bounds and (fact.kind == "level" or fact.is_bare)
        if self.is_bare and fact.is_bare:
            return self.value == fact.value
        if self.kind != fact.kind or self.kind == "vague":
            return False
        if abs(self.value - fact.value) > self.tolerance:
            return False
        if self.kind == "level":
            if self.role and fact.role and self.role != fact.role:
                return False
            return self.skill in (None, fact.skill) or (
                fact.skill is None and self.skill is not None and self.skill.lower() in fact.where
            )
        if not self.things or not fact.things:
            return self.things == fact.things
        if self.things[-1] != fact.things[-1]:
            return False
        if self.heading and fact.heading and self.heading != fact.heading:
            return False
        if self.quests and fact.quests and self.quests.isdisjoint(fact.quests):
            return False
        known = _SKILL_WORDS & (fact.where | {*fact.things})
        if self.skills and known and self.skills.isdisjoint(known):
            return False
        # "Two ore" and "two runite ore" both fit 2 × Runite ore. "Two runite bars" doesn't.
        mine, theirs = {*self.things}, {*fact.things}
        # And "three Varrock shops" is what "three shops in Varrock" are.
        return mine <= theirs or theirs <= mine <= theirs | fact.where


@dataclass(frozen=True)
class GroundedAnswer:
    text: str
    # Ids the remaining text refers to, in order of appearance.
    cited: list[str]
    sentences_withheld: int

    @property
    def content_size(self) -> int:
        """Citations and Markdown decoration alone cannot win a rewrite."""
        return sum(ch.isalnum() for ch in _CITATION.sub("", self.text))


def ground(text: str, evidence: Iterable[EvidenceCard], asked: str = "") -> GroundedAnswer:
    """The answer without its unsupported figures and whatever cites unknown evidence.

    ``asked`` is what the player wrote. It backs no figure but the numbers of choices in it.
    """
    cards = list(evidence)
    facts = {card.id: _facts(card) for card in cards}
    plans = {c.id: c._plan for c in cards if c.kind == "note" and c._plan is not None}
    echoed = {claim.value for claim in find_claims(asked) if claim.kind == "label"}
    quests = _Quests(quest for claims in facts.values() for c in claims for quest in c.quests)
    for card in cards:  # those about one quest, by their title
        if (name := _name_key(card.subject or card.title)) in quests.keys:
            is_from = frozenset({name})
            facts[card.id] = [replace(c, quests=c.quests or is_from) for c in facts[card.id]]
    withheld = 0
    filtered: list[list[tuple[str, str]]] = []
    blocks = re.split(r"\n\s*\n", text.strip())
    for block, nearby in zip(blocks, _cited_around(blocks), strict=True):
        kept_lines = []
        for line in block.splitlines():
            kept = []
            marker = _LIST_MARKER.match(line) or _BULLET.match(line)
            start = marker.end() if marker else 0
            lost_lead = orphaned = False
            for sentence in _SENTENCE_END.split(line[start:]):
                if lost_lead and _ORPHAN.match(_CITATION.sub("", sentence)):
                    orphaned = True
                if orphaned:
                    withheld += 1
                    continue
                if _is_supported(sentence, nearby, facts, echoed, quests, plans):
                    kept.append(sentence)
                    lost_lead = False
                else:
                    lost_lead = bool(marker and not kept)
                    withheld += 1
            joined = " ".join(part for part in kept if part.strip())
            kept_lines.append((line, line[:start] + joined if joined else ""))
        filtered.append(kept_lines)
    answer = _without_empty_lists(filtered)
    if not re.search(r"[^\W\d_]", _CITATION.sub("", answer)):
        answer = ""  # nothing but citations and punctuation left
    return GroundedAnswer(answer, list(dict.fromkeys(_cited_ids(answer))), withheld)


def _without_empty_lists(blocks: list[list[tuple[str, str]]]) -> str:
    """Drop a lead-in only when every item in the following list was lost."""
    empty_list = False
    in_list = False
    kept = []
    for block in reversed(blocks):
        lines = []
        for original, line in reversed(block):
            if _BULLET.match(original):
                empty_list = not line and (not in_list or empty_list)
                in_list = True
            else:
                if empty_list and _CITATION.sub("", line).rstrip(" *_").endswith(":"):
                    line = ""
                empty_list = in_list = False
            if line:
                lines.append(line)
        if lines:
            kept.append("\n".join(reversed(lines)))
    return "\n\n".join(reversed(kept)).strip()


def _is_supported(
    sentence: str,
    nearby: list[str],
    facts: dict[str, list[Claim]],
    echoed: set[Fraction],
    quests: "_Quests",
    plans: dict[str, PlanFacts],
) -> bool:
    own = _cited_ids(sentence)
    if any(card_id not in facts for card_id in own):
        return False  # whatever it says, it says so on made-up authority
    claims = [
        claim
        for claim in find_claims(sentence, quests)
        if claim.kind != "label" or claim.value not in echoed
    ]
    if not claims:
        return True
    ids = own or nearby
    if any(card_id not in facts for card_id in ids):
        return False
    if any(i in plans and _plan_supports(sentence, plans[i]) for i in own):
        return True
    known = [fact for card_id in ids for fact in facts[card_id]]
    return all(claim.is_backed_by_any(known) for claim in claims)


def _plan_supports(sentence: str, plan: PlanFacts) -> bool:
    """Match the entire cited plan statement. Never add targets to general game facts."""
    text = _CITATION.sub("", sentence).replace("*", "").strip().rstrip(".!").strip()
    progress = re.fullmatch(
        r"(?:you have |plan progress:? )?(\d+)(?: of |\s*/\s*)(\d+)"
        r" steps? (?:done|complete|completed)",
        text,
        re.IGNORECASE,
    )
    if progress:
        return progress.groups() == (str(plan.done), str(plan.total))
    completed = re.fullmatch(
        r"you (?:have )?completed (\d+)(?: of |\s*/\s*)(\d+) steps?", text, re.IGNORECASE
    )
    if completed:
        return completed.groups() == (str(plan.done), str(plan.total))
    upcoming = re.fullmatch(r"next,? train ([a-z]+) to level (\d{1,3})", text, re.IGNORECASE)
    if upcoming:
        return (canonical_skill(upcoming[1]), int(upcoming[2])) == plan.next_level
    target = re.fullmatch(
        r"(?:your |train )?([a-z]+) (?:target(?: is|:)? |to )"
        r"(?:level (\d{1,3})|(\d{1,3}(?:,\d{3}){1,2}|\d{1,9}) xp)",
        text,
        re.IGNORECASE,
    )
    if not target or not (skill := canonical_skill(target[1])):
        return False
    if target[2]:
        return (skill, int(target[2])) in plan.levels
    return (skill, int(target[3].replace(",", ""))) in plan.xp


def _facts(card: EvidenceCard) -> list[Claim]:
    if card.kind == "note":
        return []  # Personal plans are never a source for verified game figures.
    if skill := _XP_CARD.match(card.title):
        return [c for line in card.facts for c in _xp_facts(line, skill[1])]
    title = [] if card.kind in _TITLED_BY_THE_MODEL else [card.title]
    claims = []
    for line in (*title, *card.facts):
        # The profile lists current levels. The same heading in an answer can
        # introduce a checklist of requirements, so it carries no role there.
        levels = line.startswith("Skills:")
        for claim in find_claims(_OUR_IDS.sub("", line)):
            if levels and claim.kind == "level" and not claim.role:
                claim = replace(claim, role="current")
            claims.append(claim)
    if card.kind == "item" and card.subject:
        # A recorded pickup count is about the item that spawns. Never take a number
        # from the subject itself (it can repeat a model-supplied title).
        names = frozenset(_singular(word) for word in re.findall(_WORD, card.subject))
        return [replace(c, where=names) if c.things == ("spawn",) else c for c in claims]
    if card.kind != "wiki":
        return claims
    # What a page is about it needn't say again: "three stations" on the one about canoe stations.
    subject = frozenset(_singular(word) for word in re.findall(_WORD, card.title))
    claims = [replace(c, where=c.where | subject) if c.kind != "level" else c for c in claims]
    # "Levels 17-28" on a page about Farming are levels of that.
    named = {name for name in SKILLS if re.search(rf"\b{name}\b", card.title)}
    if len(named) != 1:
        return claims
    (skill,) = named
    return [replace(c, skill=skill) if c.kind == "level" and not c.skill else c for c in claims]


# The card of ``modules/quests/module.py`` with a line for every quest: "Any skill, so Farming too:
# Troll Stronghold (part of X): 10,000 XP (lamp; wiki: ...); can start now".
_XP_CARD = re.compile(r"^Quests that give (.+) XP$")
_XP_LINE = re.compile(r"^(?:Any skill, so .+? too: )?(?P<quest>.+?)(?: \(part of .+?\))?: [\d,.]+ ")
# The amounts themselves, which are those for the skill of the card, and not what the wiki says.
_XP_AMOUNT = re.compile(
    rf"(?:: | \+ )(?P<xp>\d[\d,]*(?:\.\d+)?) (?:(?:{'|'.join(SKILLS)}) )?XP"
    r"(?= \((?:lamp|wiki: )|;| \+ )"
)
_ELITE = re.compile(r"(?<!non-)(?<!non )\belite\b", re.IGNORECASE)


def _xp_facts(line: str, skill: str) -> list[Claim]:
    """What it is about, and that all of it can go to this skill, choice of the player or not."""
    where = frozenset({skill.lower()})
    claims = [
        replace(c, where=c.where | where) if c.kind == "level" and not c.skill else c
        for c in find_claims(line)
    ]
    if not (told := _XP_LINE.match(line)):
        return claims
    quests = frozenset({_name_key(told["quest"])})
    if _ELITE.search(line):
        # The wiki tells two rates apart, "2,500, or 1,250 on an elite skill". One is for others.
        its_own = {_value(match["xp"]) for match in _XP_AMOUNT.finditer(line)}
        claims = [c for c in claims if not _is_xp(c) or c.value in its_own]
    return [
        replace(c, quests=quests, where=c.where | where) if _is_reward(c) else c for c in claims
    ]


def _cited_around(blocks: list[str]) -> list[list[str]]:
    """What the sentences of each block can go by if they cite nothing themselves: all that is
    cited in it. A list counts as one with the line that leads up to it, and with the rest of
    the list, though there may be blank lines between them."""
    passages: list[list[str]] = []
    before = ""
    for block in blocks:
        leads_up = _CITATION.sub("", before).rstrip(" *_").endswith(":")
        if _BULLET.match(block) and (leads_up or _BULLET.match(before)):
            passages[-1].append(block)
        else:
            passages.append([block])
        before = block
    return [
        [card_id for part in passage for card_id in _cited_ids(part)]
        for passage in passages
        for _ in passage
    ]


# ------------------------------------------------------------------------------ citations

_CITATION = re.compile(r"\[\s*(?P<ids>E\d+(?:\s*,\s*E\d+)*)\s*\]")
# For the model to pass on. Their digits say nothing about the game.
_OUR_IDS = re.compile(r"\[(?:step_id|section) [^\]]*\]")
# The titles of these cards repeat what the model asked for, down to how many of an item. If that
# were evidence, it could look up "14 gp" and then say that something costs as much.
_TITLED_BY_THE_MODEL = frozenset({"item", "search", "travel"})
# A citation after the full stop still belongs to the sentence before it.
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?!\[\s*E\d)|(?<=[.!?]\])\s+")


def _cited_ids(text: str) -> list[str]:
    return [part.strip() for match in _CITATION.finditer(text) for part in match["ids"].split(",")]


# --------------------------------------------------------------------------------- words


def _word_set(words: str) -> frozenset[str]:
    return frozenset(words.split())


def _any_of(words: Iterable[str]) -> str:
    """As a part of a regular expression."""
    return f"(?:{'|'.join(sorted(words))})"


# Words that can stand between a number and what it counts...
_FILLERS = _word_set("additional extra free further more other each of the these those your")
# ...and words that come after it, or show that nothing was named.
_BREAKS = _word_set(
    "a about across after again all along alongside already also although always an and any "
    "apiece are around as aside at available away be because before behind below beside "
    "besides between beyond both bring but buy by called can closest collect come comes "
    "coming completed cost costs currently do done down due during each east either else "
    "every excluding finished first for from full gather get gets getting have he here "
    "however if in including inside instead into is it its just labelled left less like "
    "lie lies listed made make makes making marked may me more must near nearby nearest need "
    "needed needs next nor north not now of off on once only onto opposite or out over per plus "
    "possible required requires sell sells she shown since so south start started starts "
    "still stored such take takes than that the them then there they this through to together "
    "too total toward towards under unless until up us use uses using versus via was were "
    "west when where whereas which while whose will with within without yet you your"
)
# Participles that can modify a noun when leading ("4 healing items") but start a clause
# after a counted noun ("3 static lamps granting 50,000 experience").
_TRAILING_PARTICIPLES = _word_set(
    "granting giving requiring costing awarding offering needing holding containing dealing "
    "restoring healing providing yielding taking worth"
)
# What there can be a number of without it being a figure: "two ways".
_IDEA = _any_of(
    _word_set("way option method thing reason route approach possibility choice alternative")
)
_IDEAS = _any_of(
    _word_set("ways options methods things reasons routes approaches possibilities")
    | _word_set("choices alternatives")
)
# What they can be called without it being about anything in the game. No place for an item, a skill
# or a kind of money: "the 2 runite ore method" needs that much ore.
_KINDS_OF_IDEA = _word_set(
    "alternative available bad basic best better big certain cheap cheaper cheapest clear close "
    "closer closest common confirmed convenient decent different direct distinct early easier "
    "easiest easy effective efficient entire fast faster fastest final free general good great "
    "guaranteed helpful important indirect known last late little long longer longest main major "
    "minor nearest necessary new next normal notable obvious old popular possible practical "
    "quick quicker quickest real realistic reasonable recommended reliable remaining safe safer "
    "safest sensible separate short shorter shortest similar simple simpler simplest single slow "
    "slower slowest small solid specific standard such sure tricky unconfirmed useful usual "
    "valid viable whole worst worthwhile"
)
_UP_TO_AN_IDEA = rf"^(?:\s+of)?(?:\s+{_any_of(_FILLERS | _KINDS_OF_IDEA)})*\s+"
_SOME_IDEAS = re.compile(rf"{_UP_TO_AN_IDEA}{_IDEAS}\b(?!-)", re.IGNORECASE)
# "One good way", "one side of it". But "one choice plank" is a plank.
_ONE_IDEA = re.compile(
    rf"{_UP_TO_AN_IDEA}(?:{_IDEA}|place|source|day|side|end|moment)\b(?!-)"
    rf"(?:(?<!choice)(?<!alternative)|(?=\s*(?:$|[^\w\s]|{_any_of(_BREAKS)}\b)))",
    re.IGNORECASE,
)


# -------------------------------------------------------------------------------- numbers

_SCALES = {
    "k": 1_000,
    "m": 1_000_000,
    "b": 1_000_000_000,
    "bn": 1_000_000_000,
    "hundred": 100,
    "thousand": 1_000,
    "million": 1_000_000,
    "billion": 1_000_000_000,
}
_FIGURE = r"\d[\d,]*(?:\.\d+)?"
_NUMBER = re.compile(
    rf"(?P<odds>(?P<top>{_FIGURE})\s*(?:/|\bin\b|\bout of\b)\s*(?:every\s+)?(?P<bottom>{_FIGURE}))"
    rf"|(?P<figure>{_FIGURE})"
    r"(?:(?P<letter>k|m|bn|b)(?![a-z])|\s*(?P<word>hundred|thousand|million|billion)\b)?"
    r"|\b(?P<vague>(?:dozen|hundred|thousand|million|billion|couple)s?|half)\b",
    re.IGNORECASE,
)
_SKILL = "|".join(sorted([*SKILLS, "Defense", "Runecraft"], key=len, reverse=True))
_LEVEL_BEFORE = re.compile(
    rf"(?:\b(?P<skill>{_SKILL})\s*(?:levels?|lvls?)?|\b(?:level|lvl)s?)\s*"
    r"(?:of|is|at|to|from|:|-|\()?\s*"
    r"(?:(?:at least|only|just|currently|now|still|already|about)\s+)?(?:(?:level|lvl)\s+)?$",
    re.IGNORECASE,
)
# "75 Magic" is a level, but in "75 Magic logs" the skill's name is part of an item's.
_LEVEL_AFTER = re.compile(
    rf"^\+?\s*(?:levels?\s*)?(?:in\s+|of\s+)?(?P<skill>{_SKILL})(?=\s*(?:$|[^\w\s]|"
    rf"(?:levels?|minimum|{_any_of(_BREAKS)})\b))",
    re.IGNORECASE,
)
_COINS_AFTER = re.compile(r"^\s*(?:gp|coins?|gold(?! \w*(?:bar|ore)))\b", re.IGNORECASE)
# "Costs 14" is about money even without a unit.
_PRICE_BEFORE = re.compile(
    r"\b(?:costs?|costing|priced?|prices|worth|pay|paying|paid|spend|spending"
    r"|(?:buy|buys|bought|sell|sells|sold|go|goes)\b[^.;:,\d]{0,40}\bfor)\b[^.;:,\d]{0,20}$",
    re.IGNORECASE,
)
# "17-28", "20 to 30": one range, so if one end of it is a level, both are.
_RANGE = re.compile(rf"[-–]|\s*(?:{_SKILL})?\s*(?:→|\bto|\bup to)\s*", re.IGNORECASE)
_SPACED_RANGE = re.compile(r"\s+[-–—]\s+")
_AND_SO_ON = re.compile(r"\s*(?:,\s*(?:and|or)?|and|or|/)\s*", re.IGNORECASE)
# "Your Hunter is 19, so you are short of the 32 that it needs."
_WHAT_IT_TAKES = re.compile(
    r"\s+(?:(?:that|which|it|you|is|are|it's|that's|you'll)\s+)*(?:needs?|needed|requires?|required)\b",
    re.IGNORECASE,
)
# "You need 32 Hunter, but you only have 19."
_HAS_INSTEAD = re.compile(
    r"[^.;:\d]*\b(?:have|has|had|at|yours is|you're|you are)\s+"
    r"(?:(?:only|just|at|currently|level)\s+)*",
    re.IGNORECASE,
)
_BELOW_REQUIRED = re.compile(
    r"[,\s(–—-]*(?:below|under|short of|less than)\s+(?:the\s+)?(?:required|needed|minimum)\s+",
    re.IGNORECASE,
)
_SKILL_FIRST = re.compile(rf"^\s*(?:{_SKILL})\b", re.IGNORECASE)
_CURRENT_LEVEL = re.compile(
    rf"\b(?:have|has|you(?:['’]re| are) at|your (?:{_SKILL})(?: level)? (?:is|at))"
    r"\s+(?:(?:only|just|currently|already|level|lvl|at)\s+)*$",
    re.IGNORECASE,
)
_REQUIRED_LEVEL = re.compile(
    r"\b(?:(?:requirement|prerequisite skill) \(\w+\)(?: for [^:\n]+)?:"
    r"|(?:needs?|needed|requires?|required)(?: to have)?\b:?"
    r"|(?:must|should|have to|make sure you|once you|until you) have\b:?)"
    rf"\s*(?:(?:a|an|{_SKILL}|level|lvl|of|at least|minimum|is|to)\s+)*$",
    re.IGNORECASE,
)
_REQUIRED_AFTER = re.compile(
    rf"^\s*(?:(?:{_SKILL})\s+)?(?:is\s+)?(?:required|needed)\b", re.IGNORECASE
)
# The number of a choice, not of things.
_LABEL_BEFORE = re.compile(r"(?:#|\b(?:options?|choices?|canoes?)\s)\s*[\"'“‘(]?$", re.IGNORECASE)
_LABEL_IF_BARE = re.compile(
    r"\b(?:number|key|press|pressing|button|slot|stop|station)\s*:?\s*[\"'“‘(]?$", re.IGNORECASE
)
_ORDINAL_AFTER = re.compile(r"^(?:st|nd|rd|th)\b", re.IGNORECASE)
# "The northern half", "the second half", "halfway", but not "half a million" or "half the price".
_HALF_OF_A_WHOLE = re.compile(
    r"\b(?:first|second|other|northern|southern|eastern|western|upper|lower|top|bottom|left|right"
    r"|latter|better)\s+$",
    re.IGNORECASE,
)
_PERCENT_AFTER = re.compile(r"^\s*(?:%|per\s?cent\b)", re.IGNORECASE)
_ORPHAN = re.compile(
    r"""^[\s*_`"“']*(?:it|this|that|they|these|those|them|(?:save|use|keep|do)\s+(?:it|them))\b""",
    re.IGNORECASE,
)
_BULLET = re.compile(r"\s*(?:[-*•+]|\d{1,2}[.)])\s")
_LIST_MARKER = re.compile(r"^\s*(?:[-*•]\s+)?\d{1,2}[.)]\s+")
_GAME_NAME = re.compile(r"\bRuneScape 3\b|\bRS3\b", re.IGNORECASE)


def find_claims(text: str, quests: "_Quests | None" = None) -> list[Claim]:
    """Every number in the text, spelled out or not, with what it seems to measure.

    With ``quests``, those on the cards, also which of them it says that experience is from.
    """
    # The answer is shown as Markdown, where "&#49;4" reads as "14".
    text = unicodedata.normalize("NFKC", html.unescape(_CITATION.sub(" ", text)))
    text = text.replace("\N{FRACTION SLASH}", "/")  # what NFKC makes of "½"
    text = _GAME_NAME.sub("", re.sub(r"[*_`~]", "", text))
    text = _spelled_as_digits(text)
    claims: list[Claim] = []
    spans: list[tuple[int, int]] = []
    end = 0
    for match in _numbers(text):
        if _is_no_figure(match, text):
            continue
        claim = _claim(match, text)
        if claims:
            claims[-1], claim = _as_levels(
                claims[-1], text[end : match.start()], claim, text[match.end() :]
            )
        claims.append(claim)
        end = match.start() + len(match[0].rstrip(","))  # which "28, 35" has in the figure
        spans.append((match.start(), end))
    # Work backwards so that "130, 137.5, or 142.5 XP" assigns XP to all three.
    for i in range(len(claims) - 2, -1, -1):
        earlier, later = claims[i : i + 2]
        gap = text[spans[i][1] : spans[i + 1][0]]
        dash = re.fullmatch(r"\s*[-–]\s*", gap)
        if dash and (
            earlier.kind == later.kind == "level"
            or (earlier.kind == later.kind == "plain" and earlier.is_bare and later.is_bare)
        ):
            bounds = (earlier.value, later.value)
            claims[i] = replace(earlier, bounds=bounds)
            claims[i + 1] = replace(later, bounds=bounds)
        elif (
            earlier.kind == "plain"
            and earlier.is_bare
            and (dash or _AND_SO_ON.fullmatch(gap))
            and not later.is_bare
            and later.kind in {"plain", "coins", "percent"}
        ):
            claims[i] = replace(
                earlier,
                kind=later.kind,
                things=later.things,
                skill=later.skill,
                heading=later.heading,
            )
    # Assign roles after inferring the skill of bare numbers like "(you have 52)".
    # Limit cues to the gap beside this number so "need" cannot override "have".
    for i, claim in enumerate(claims):
        if claim.kind != "level":
            continue
        start, stop = spans[i]
        before = text[spans[i - 1][1] if i else 0 : start]
        after = text[stop : spans[i + 1][0] if i + 1 < len(spans) else None]
        role: LevelRole | None = None
        if _REQUIRED_LEVEL.search(before) or _REQUIRED_AFTER.match(after):
            role = "required"
        elif _CURRENT_LEVEL.search(before):
            role = "current"
        elif i and _AND_SO_ON.fullmatch(_SKILL_FIRST.sub("", before)):
            role = claims[i - 1].role
        if role:
            claims[i] = replace(claim, role=role)
    return quests.attribute(text, claims, spans) if quests else claims


def _numbers(text: str) -> Iterable[re.Match[str]]:
    """A slash before an explicit unit can separate amounts. Keep 1/128 odds intact."""
    for match in _NUMBER.finditer(text):
        if match["odds"] and "/" in match[0] and _value(match["top"]) > 1:
            after = re.sub(rf"^(?:\s*/\s*{_FIGURE})+", "", text[match.end() :])
            if re.match(r"\s+(?:chance|odds|probability|drop rate)\b", after, re.I):
                yield match
                continue
            if (
                _PERCENT_AFTER.match(after)
                or _COINS_AFTER.match(after)
                or _LEVEL_AFTER.match(after)
                or _things_counted("", after)
            ):
                yield from _NUMBER.finditer(text, *match.span("top"))
                yield from _NUMBER.finditer(text, *match.span("bottom"))
                continue
        yield match


def _is_no_figure(match: re.Match[str], text: str) -> bool:
    """A number that measures nothing: "the 1st time", "the northern half", "2 ways"."""
    before, after = text[: match.start()], text[match.end() :]
    if match["vague"]:
        is_half = match["vague"].lower() == "half"
        if is_half and (_HALF_OF_A_WHOLE.search(before) or re.match(r"[\s-]?way\b", after)):
            return True
        return match["vague"].lower() == "couple" and _SOME_IDEAS.match(after) is not None
    if match["odds"] or match["letter"] or match["word"]:
        return False
    if _ORDINAL_AFTER.match(after):
        return True
    return _value(match["figure"]) < 10 and _SOME_IDEAS.match(after) is not None


def _as_levels(earlier: Claim, between: str, later: Claim, after: str) -> tuple[Claim, Claim]:
    """Both, but as levels if one is and the other goes with it."""
    kinds = {earlier.kind, later.kind}
    # In "40 Construction - 6 maple planks" that is no range.
    is_range = _RANGE.fullmatch(between) or (_SPACED_RANGE.fullmatch(between) and later.is_bare)
    if is_range and "level" in kinds and (earlier.is_bare or later.is_bare or kinds == {"level"}):
        skill = earlier.skill or later.skill
        return Claim(earlier.value, "level", skill=skill), Claim(later.value, "level", skill=skill)
    if earlier.kind == "level" and later.is_bare:
        goes_on = _AND_SO_ON.fullmatch(between) or _WHAT_IT_TAKES.match(after)
        apart = _SKILL_FIRST.sub("", between)
        below = earlier.value < later.value and _BELOW_REQUIRED.fullmatch(apart)
        if goes_on or _HAS_INSTEAD.fullmatch(apart) or below:
            return earlier, Claim(later.value, "level", skill=earlier.skill)
    return earlier, later


def _claim(match: re.Match[str], text: str) -> Claim:
    if match["vague"]:
        return Claim(Fraction(0), "vague")  # "thousands": can't be checked, so never passes
    if match["odds"]:
        bottom = _value(match["bottom"])
        return Claim(_value(match["top"]) / bottom, "odds") if bottom else Claim(bottom, "vague")
    scale = _SCALES.get((match["letter"] or match["word"] or "").lower(), 1)
    value = _value(match["figure"]) * scale
    decimals = len(match["figure"].partition(".")[2])
    tolerance = Fraction(scale, 2 * 10**decimals) if scale > 1 else Fraction(0)
    before, after = text[: match.start()], text[match.end() :]
    if _PERCENT_AFTER.match(after):
        return Claim(value, "percent")
    if _COINS_AFTER.match(after):
        return Claim(value, "coins", tolerance=tolerance)
    if found := _LEVEL_AFTER.match(after) or _LEVEL_BEFORE.search(before):
        skill = found["skill"]
        return Claim(value, "level", skill=canonical_skill(skill) if skill else None)
    if _LABEL_BEFORE.search(before):
        return Claim(value, "label")
    things = _things_counted(before, after)
    if _TILE_WALK.match(after) or (
        things
        and things[0] in _DISTANCE
        and (_DISTANCE_WORDS.issuperset(things) or _HEADING_AFTER.match(after))
    ):
        heading = _heading(before, after)
        return Claim(value, "plain", tolerance=tolerance, things=("tile",), heading=heading)
    if things and things[-1] == "xp" and (into := _SKILLS_OF_XP.match(after)):
        named = [
            canonical_skill(name) for name in re.findall(_SKILL, into["skills"], re.IGNORECASE)
        ]
        things = (*(skill.lower() for skill in named if skill), *things)
    if not things and _PRICE_BEFORE.search(before):
        return Claim(value, "coins", tolerance=tolerance)
    if not things and (_LABEL_IF_BARE.search(before) or _is_in_brackets(before, after)):
        return Claim(value, "label")
    return Claim(value, "plain", tolerance=tolerance, things=things, where=_where(after))


# ------------------------------------------------------------------------------- distances

_TILE_WALK = re.compile(r"^[-‐‑](?:tile|square) walk\b", re.IGNORECASE)
_DISTANCE = frozenset({"tile", "square"})
# "57 tiles W" isn't about a kind of tile.
_DISTANCE_WORDS = _DISTANCE | _word_set("n ne e se s sw w nw walk")
_POINT = (
    r"(?:(?:north|south)[\s-]?(?:east|west)|north|south|east|west)(?:ward|wards|ern|erly)?"
    r"|[NS][EW]|[NSEW]"
)
# "57 tiles W of there", "57 tiles to the north-west", "57 tiles due west", "57 tiles away, west".
_HEADING_AFTER = re.compile(
    r"^(?:\s+|[-‐‑])(?:tiles?|squares?)\b[\s,(]*"
    r"(?:(?:away|further|farther|or so|directly|due|just|to"
    rf"|toward|towards|the|roughly|about|walk|direction|going|heading)[\s,]+)*(?P<point>{_POINT})\b",
    re.IGNORECASE,
)
# "Walk west for 57 tiles", "west, about 57 tiles"
_HEADING_BEFORE = re.compile(
    rf"\b(?P<point>{_POINT})[\s,(]+(?:(?:for|about|around|roughly|some|another|by|of|it|is)[\s,]+)*$",
    re.IGNORECASE,
)


def _heading(before: str, after: str) -> str | None:
    found = _HEADING_AFTER.match(after) or _HEADING_BEFORE.search(before)
    if not found:
        return None
    point = found["point"].lower()
    if len(point) <= 2:
        return point if found["point"].isupper() else None  # "57 tiles, e.g."
    return "".join(word[0] for word in re.findall("north|south|east|west", point))


def _is_in_brackets(before: str, after: str) -> bool:
    return before.endswith("(") and after.startswith(")")


# ------------------------------------------------------------------------- what is counted


_TIMES_AFTER = re.compile(r"^\s*[x×](?=\s)", re.IGNORECASE)
_TIMES_BEFORE = re.compile(r"\s*[(]?[x×]\s*$", re.IGNORECASE)
_WORD = r"[^\W\d_][\w'’-]*"
_WORDS_AFTER = re.compile(rf"^(?:\s+{_WORD})+")
_WORDS_BEFORE = re.compile(rf"(?:{_WORD}\s+)*{_WORD}$")


def _things_counted(before: str, after: str) -> tuple[str, ...]:
    """What a number counts: "2 × Runite ore", "two more runite ores" and "Runite ore × 2" are
    all ("runite", "ore")."""
    after = _TIMES_AFTER.sub("", after)
    after = re.sub(r"^\s+qp\b", " quest point", after, flags=re.I)
    if match := _WORDS_AFTER.match(after):
        words = match[0].split()
        while words and words[0].lower() in _FILLERS:
            del words[0]
        if things := _until_break(words):
            return things
    times = _TIMES_BEFORE.search(before)
    if times and (match := _WORDS_BEFORE.search(before[: times.start()])):
        return _until_break(match[0].split()[::-1])[::-1]
    return ()


_WHERE = re.compile(
    rf"^(?:\s+{_WORD}){{1,4}}?\s+(?:in|at|on|near|around|of)\s+(?:the\s+)?(?P<name>[A-Z][\w'’-]*)"
)


def _where(after: str) -> frozenset[str]:
    """The place in "three shops in Varrock"."""
    found = _WHERE.match(after)
    return frozenset({_singular(found["name"])}) if found else frozenset()


def _until_break(words: list[str]) -> tuple[str, ...]:
    kept: list[str] = []
    for word in words:
        root = word.lower().partition("-")[0]
        if root in _BREAKS or (kept and root in _TRAILING_PARTICIPLES):
            break
        kept.append(word)
    units = tuple(_singular(word) for word in kept)
    # "2,812.4 Attack XP lamp" measures XP, just as "2,812.4 Attack XP (lamp)" does.
    # Never strip containers from another unit (e.g. quest point lamps).
    if (
        len(units) >= 2
        and units[-2] == "xp"
        and units[-1]
        in {
            "immediately",
            "directly",
            "earned",
            "gained",
            "lamp",
            "tome",
            "book",
            "star",
            "reward",
            "drop",
        }
    ):
        return units[:-1]
    return units


_EXPERIENCE = frozenset({"xp", "exp", "experience"})


def _singular(word: str) -> str:
    word = word.lower().replace("’", "'").removesuffix("'s").rstrip("'-")
    if word in _EXPERIENCE:
        return "xp"
    if word.endswith("ies") and len(word) > 4:
        return f"{word[:-3]}y"
    if word.endswith(("ches", "shes", "sses", "xes")):
        return word[:-2]
    return word[:-1] if word.endswith("s") and not word.endswith("ss") else word


# ------------------------------------------------------------------------------ experience

_SKILL_WORDS = frozenset(skill.lower() for skill in SKILLS)
_SKILL_LIST = rf"(?:{_SKILL})(?:(?:\s*[,/&]\s*|\s+)(?:(?:and|or)\s+)?(?:{_SKILL}))*"
# "7,000 XP in Farming", "... experience (Farming)", "... XP towards your Farming skill"
_SKILLS_OF_XP = re.compile(
    rf"^\s*(?:{_WORD}\s+){{0,3}}?(?:xp|exp|experience)\b[\s:(–-]*"
    r"(?:(?:lamp|tome|book|star|reward|drop|point)s?\s+)?"
    r"(?:(?:in|into|to|toward|towards|for|on|of|both|the|your|each|either)\s+)*"
    rf"(?P<skills>{_SKILL_LIST})\b",
    re.IGNORECASE,
)
_SKILL_SAID = re.compile(rf"\b(?:{'|'.join(SKILLS)})\b")
# "at 42 Crafting", "Mining level 60": what it takes, not what it gives.
_LEVEL_SAID = re.compile(
    rf"\b\d+\s+(?:{_SKILL})\b(?!\s+(?:xp|exp|experience)\b)|\b(?:{_SKILL})\s+(?:levels?\s+)?\d+\b"
    r"(?![,.]?\d)(?!\s*(?:xp|exp|experience)\b)",
    re.IGNORECASE,
)
_GIVES = (
    r"(?:gives?|gave|grants?|awards?|rewards?|provides?|yields?|offers?|earns?|gets?|is worth|has)"
)
# Of what gives experience: "Cook's Assistant gives", "24,000 XP from Cook's Assistant".
_TITLE = (
    r"[A-Z][\w'’]*(?:(?:\s+|:\s+|-)(?:(?:of|the|a|an|in|to|and|my|for|at|on)\s+)*[A-Z0-9][\w'’]*)*"
)
_SAID_TO_GIVE = re.compile(
    rf"\b(?P<name>{_TITLE})[!?]?\s+(?:(?:quest|also|only|alone)\s+)*{_GIVES}\b"
)
_SAID_TO_BE_FROM = re.compile(
    rf"\b(?:from|[Cc]ompleting|[Ff]inishing|[Dd]oing)\s+(?:the\s+)?(?P<name>{_TITLE})"
)
# What starts a sentence without being a name.
_NO_NAME = _word_set(
    "a all an another any both completing doing each every finishing first he here however it its "
    "next no one only she so some that the then there these they this those which with you your "
    "lamp lamps quest quests xp"
)

# Between the names of several quests: "the Rum Deal quest (started) and the Swan Song quest".
_JOINS = r"(?:\b(?:and|or|plus|as\s+well\s+as|(?:along|together)\s+with)\b|[&/])"
_AFTER_NAME = r"[\s\"“”]*(?:quests?\b\s*)?(?:\([^()\d]*\)\s*)?"
_BETWEEN_NAMES = re.compile(rf"{_AFTER_NAME},?\s*(?:{_JOINS}\s*)?(?:the\s+)?[\"“]?")
_ALONG_BEFORE = re.compile(
    rf"\b(?P<name>{_TITLE}){_AFTER_NAME},?\s*{_JOINS}\s*(?:the\s+)?[\"“]?$"
    # "Dragon Slayer, Rum Deal and Swan Song", but not "In Morytania, Rum Deal and Swan Song"
    r"|(?:^|(?<=[Bb]oth\s)|(?<=,\s))(?!(?:After|As|At|Before|Besides|By|For|From|In|Like|On|Once|To"
    rf"|Unlike|With|Without)\b)(?P<listed>{_TITLE}),\s*$"
)
_ALONG_AFTER = re.compile(
    rf"{_AFTER_NAME},?\s*{_JOINS}\s*(?:the\s+)?[\"“]?(?P<name>{_TITLE})"
    rf"|{_AFTER_NAME},\s*(?P<listed>{_TITLE})(?=\s*(?:,|{_JOINS}))"
)
# What says that it goes for every one of them.
_EACH = re.compile(
    r"\b(?:each|both|apiece|every\s+one|all\s+(?:of|three|four|five|gives?|grants?|awards?)"
    r"|the\s+same)\b",
    re.IGNORECASE,
)
_EACH_NEXT = re.compile(rf"{_AFTER_NAME},?\s*(?:each|both|all)\b", re.IGNORECASE)
_CLAUSE_END = re.compile(r"[;:()]|\.(?!\d)|\b(?:so|but|while|whereas)\b", re.IGNORECASE)


def _is_xp(claim: Claim) -> bool:
    return claim.kind == "plain" and "xp" in claim.things


def _is_reward(claim: Claim) -> bool:
    # A lamp count also belongs to one quest, even without a quoted XP amount.
    return _is_xp(claim) or claim.things[-1:] == ("lamp",)


def _name_key(name: str) -> str:
    """The same however it is written: "The Fremennik Trials", "fremennik trials quest"."""
    name = re.sub(r"['’`]|\((?:mini)?quest\)", "", name.lower())
    words = re.findall(r"\w+", name)
    if len(words) > 1 and words[0] == "the":
        del words[0]
    return " ".join(words)


class _Quests:
    """Those that the cards have the experience of, to find them in an answer."""

    def __init__(self, keys: Iterable[str]) -> None:
        # The longest first: "Dimension of Disaster: Curse of Arrav" isn't the whole of it.
        self.keys = frozenset(keys)
        names = []
        for key in sorted(self.keys, key=len, reverse=True):
            words = [r"['’`]?".join(word) for word in key.split()]
            # "Contact" is a quest, and "contact" a word like any other.
            is_word = len(words) == 1
            names.append(
                key[0].upper() + words[0][1:] if is_word else rf"(?i:{r'\W+'.join(words)})"
            )
        self._names = re.compile(rf"\b(?:{'|'.join(names)})(?!\w)")

    def attribute(
        self, text: str, claims: list[Claim], spans: list[tuple[int, int]]
    ) -> list[Claim]:
        """The same, with the quests that they are said to be from and the skills it is about."""
        if not self.keys or not any(map(_is_reward, claims)):
            return claims
        groups = self._groups(text)
        rest = _LEVEL_SAID.sub(" ", self._names.sub(" ", text))
        skills = frozenset(skill.lower() for skill in _SKILL_SAID.findall(rest))
        done = []
        for i, (claim, (start, end)) in enumerate(zip(claims, spans, strict=True)):
            if _is_reward(claim):
                following = spans[i + 1][0] if i + 1 < len(spans) else len(text)
                quests = self._of(text, groups, start, end, following)
                own = _SKILL_WORDS.intersection(claim.things)
                claim = replace(claim, quests=quests, skills=own or skills)
            done.append(claim)
        return self._of_each(text, groups, done, spans)

    def _of_each(
        self,
        text: str,
        groups: list[tuple[int, int, frozenset[str]]],
        claims: list[Claim],
        spans: list[tuple[int, int]],
    ) -> list[Claim]:
        """The same, with whether they are about each of several quests: "Rum Deal and Swan Song
        both give 7,000 XP" isn't true if only one of them does."""
        ends = [0]
        # Not at what is in a name: "Dimension of Disaster: Curse of Arrav".
        for match in _CLAUSE_END.finditer(self._names.sub(lambda m: "_" * len(m[0]), text)):
            ends += [match.start(), match.end()]
        ends.append(len(text))

        def clause(start: int, end: int) -> str:
            return text[max(e for e in ends if e <= start) : min(e for e in ends if e >= end)]

        done = []
        for claim, span in zip(claims, spans, strict=True):
            group = next((group for group in groups if group[2] == claim.quests), None)
            if group and _is_reward(claim):
                quests = self._named_with(text, groups, group)
                said = _EACH.findall(f"{clause(*span)} {clause(*group[:2])}")
                # "Both give Farming XP: 7,000 XP and 24,000 XP" has one for each.
                alike = [(c.quests, c.skills) for c in claims].count((claim.quests, claim.skills))
                has_its_own = {word.lower() for word in said} == {"both"} and alike >= len(quests)
                if said and len(quests) > 1 and not has_its_own:
                    claim = replace(claim, quests=quests, is_of_each=True)
            done.append(claim)
        return done

    @staticmethod
    def _named_with(
        text: str,
        groups: list[tuple[int, int, frozenset[str]]],
        group: tuple[int, int, frozenset[str]],
    ) -> frozenset[str]:
        """The quests of the group and what else is named along with them, on the cards or not."""
        start, end, quests = group
        if _EACH_NEXT.match(text[end:]):
            # "Rum Deal, which is started, and Swan Song each give"
            quests = quests.union(*(names for _, other_end, names in groups if other_end <= start))
        for match in (_ALONG_BEFORE.search(text[:start]), _ALONG_AFTER.match(text[end:])):
            name = _name_key(match["name"] or match["listed"]) if match else ""
            if {*name.split()} - _NO_NAME - _SKILL_WORDS:
                quests |= {name}
        return quests

    def _groups(self, text: str) -> list[tuple[int, int, frozenset[str]]]:
        """Where which are named. "Rum Deal, Swan Song and Dream Mentor give" is about any of
        them, but "Unlike Rum Deal, Swan Song gives" isn't."""
        groups: list[tuple[int, int, frozenset[str]]] = []
        row: list[re.Match[str]] = []
        between = ""

        def close() -> None:
            if row and re.search(_JOINS, between):
                names = frozenset(_name_key(match[0]) for match in row)
                groups.append((row[0].start(), row[-1].end(), names))
            else:
                groups.extend((m.start(), m.end(), frozenset({_name_key(m[0])})) for m in row)
            row.clear()

        for match in self._names.finditer(text):
            gap = text[row[-1].end() : match.start()] if row else ""
            if row and not _BETWEEN_NAMES.fullmatch(gap):
                close()
                gap = ""
            row.append(match)
            between = gap
        close()
        return groups

    def _of(
        self,
        text: str,
        groups: list[tuple[int, int, frozenset[str]]],
        start: int,
        end: int,
        following: int,
    ) -> frozenset[str]:
        """The one that comes right after it, as in "7,000 XP from Rum Deal". If none does, the
        last one before it, or else the first after it."""
        for group_start, _, names in groups:
            if end <= group_start < following and _INTRODUCES.search(text[end:group_start]):
                return names
        before = [names for _, group_end, names in groups if group_end <= start]
        if before:
            return before[-1]
        if groups:
            return groups[0][2]
        # None of them. It may still name one that isn't on the cards.
        for pattern in (_SAID_TO_GIVE, _SAID_TO_BE_FROM):
            for match in pattern.finditer(text):
                name = _name_key(match["name"])
                words = {*name.split()}
                if words - _NO_NAME - _SKILL_WORDS:
                    return frozenset({name})
        return frozenset()


_INTRODUCES = re.compile(
    r"(?:\b(?:from|by|for|in|via|through|during|completing|finishing|doing)\s+(?:the\s+)?"
    r"|\()[\"“*_]*$",
    re.IGNORECASE,
)


def _value(figure: str) -> Fraction:
    return Fraction(figure.replace(",", ""))


_UNITS = {
    **{"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7},
    **{"eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13},
    **{"fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18},
    "nineteen": 19,
}
_TENS = {
    **{"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50},
    **{"sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90},
}
_SPELLED_PART = "|".join([*_UNITS, *_TENS, "hundred", "thousand", "million", "billion"])
_SPELLED = re.compile(
    rf"\b(?:an?\s+(?=hundred|thousand|million|billion))?(?<![\d.]\s)(?:{_SPELLED_PART})"
    rf"(?:(?:\s+and\s+|[\s-]+)(?:{_SPELLED_PART}))*\b",
    re.IGNORECASE,
)

# "One" is a number in "one GP" and "one ore", but not in "the one in Varrock", "one of them" or
# "one way".
_NOT_A_COUNT_BEFORE = re.compile(
    r"\b(?:this|that|which|any|each|every|no|another)\s+$", re.IGNORECASE
)
_ONE_IN = re.compile(rf"^\s+(?:in|out\s+of)\s+(?:every\s+)?(?:\d|{_SPELLED_PART})", re.IGNORECASE)
_A_COIN = re.compile(
    r"\b(?:an?|a\s+single|a\s+lone)\s+(?=(?:gp|coin)\b(?!\s+(?:pouch|bag)))", re.IGNORECASE
)


def _is_count(before: str, after: str) -> bool:
    """Whether "one", between these, is a number."""
    if _ONE_IN.match(after) or _COINS_AFTER.match(after) or _LEVEL_BEFORE.search(before):
        return True
    if _NOT_A_COUNT_BEFORE.search(before) or re.match(r"\s+of\b", after, re.IGNORECASE):
        return False
    if _TIMES_AFTER.match(after) or _PERCENT_AFTER.match(after) or _LEVEL_AFTER.match(after):
        return True
    if _ONE_IDEA.match(after):
        return False
    if not _things_counted("", after):
        is_named = re.search(r"\bthe\s+$", before, re.IGNORECASE)
        return bool(_PRICE_BEFORE.search(before)) and not is_named
    return True


def _spelled_as_digits(text: str) -> str:
    text = _A_COIN.sub("one ", text)

    def convert(match: re.Match[str]) -> str:
        words = [w for w in re.split(r"[\s-]+", match[0].lower()) if w not in ("a", "an", "and")]
        if words == ["one"] and not _is_count(text[: match.start()], text[match.end() :]):
            return match[0]
        total, group = 0, 0
        for word in words:
            if word in _UNITS:
                group += _UNITS[word]
            elif word in _TENS:
                group += _TENS[word]
            elif word == "hundred":
                group = (group or 1) * 100
            else:
                total += (group or 1) * _SCALES[word]
                group = 0
        return str(total + group)

    return _SPELLED.sub(convert, text)
