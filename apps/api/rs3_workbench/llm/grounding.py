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
"""

import html
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, replace
from fractions import Fraction
from itertools import takewhile
from typing import Literal

from rs3_workbench.core.skills import SKILLS, canonical_skill
from rs3_workbench.llm.tool_registry import EvidenceCard

Kind = Literal["plain", "label", "coins", "level", "percent", "odds", "vague"]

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

    @property
    def is_bare(self) -> bool:
        """Whether nothing says what it measures. It may be the number of a choice, "(4)"."""
        return self.kind == "label" or (self.kind == "plain" and not self.things)

    def is_backed_by(self, fact: "Claim") -> bool:
        if self.is_bare and fact.is_bare:
            return self.value == fact.value
        if self.kind != fact.kind or self.kind == "vague":
            return False
        if abs(self.value - fact.value) > self.tolerance:
            return False
        if self.kind == "level":
            return self.skill in (None, fact.skill)
        if not self.things or not fact.things:
            return self.things == fact.things
        if self.things[-1] != fact.things[-1]:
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


def ground(text: str, evidence: Iterable[EvidenceCard], asked: str = "") -> GroundedAnswer:
    """The answer without its unsupported figures and whatever cites unknown evidence.

    ``asked`` is what the player wrote. It backs no figure but the numbers of choices in it.
    """
    facts = {card.id: _facts(card) for card in evidence}
    echoed = {claim.value for claim in find_claims(asked) if claim.kind == "label"}
    withheld = 0
    kept_blocks = []
    blocks = re.split(r"\n\s*\n", text.strip())
    for block, nearby in zip(blocks, _cited_around(blocks), strict=True):
        kept_lines = []
        for line in block.splitlines():
            kept = []
            marker = _LIST_MARKER.match(line)
            start = marker.end() if marker else 0
            for sentence in _SENTENCE_END.split(line[start:]):
                if _is_supported(sentence, nearby, facts, echoed):
                    kept.append(sentence)
                else:
                    withheld += 1
            if joined := " ".join(part for part in kept if part.strip()):
                kept_lines.append(line[:start] + joined)
        if kept_lines:
            kept_blocks.append("\n".join(kept_lines))
    answer = "\n\n".join(kept_blocks).strip()
    if not re.search(r"[^\W\d_]", _CITATION.sub("", answer)):
        answer = ""  # nothing but citations and punctuation left
    return GroundedAnswer(answer, list(dict.fromkeys(_cited_ids(answer))), withheld)


def _is_supported(
    sentence: str, nearby: list[str], facts: dict[str, list[Claim]], echoed: set[Fraction]
) -> bool:
    own = _cited_ids(sentence)
    if any(card_id not in facts for card_id in own):
        return False  # whatever it says, it says so on made-up authority
    claims = [
        claim
        for claim in find_claims(sentence)
        if claim.kind != "label" or claim.value not in echoed
    ]
    if not claims:
        return True
    ids = own or nearby
    if any(card_id not in facts for card_id in ids):
        return False
    known = [fact for card_id in ids for fact in facts[card_id]]
    return all(any(claim.is_backed_by(fact) for fact in known) for claim in claims)


def _facts(card: EvidenceCard) -> list[Claim]:
    title = [] if card.kind in _TITLED_BY_THE_MODEL else [card.title]
    claims = [c for line in (*title, *card.facts) for c in find_claims(_OUR_IDS.sub("", line))]
    if card.kind != "wiki":
        return claims
    # What a page is about it needn't say again: "three stations" on the one about canoe stations.
    subject = frozenset(_singular(word) for word in re.findall(_WORD, card.title))
    claims = [replace(c, where=c.where | subject) for c in claims]
    # "Levels 17-28" on a page about Farming are levels of that.
    named = {name for name in SKILLS if re.search(rf"\b{name}\b", card.title)}
    if len(named) != 1:
        return claims
    (skill,) = named
    return [replace(c, skill=skill) if c.kind == "level" and not c.skill else c for c in claims]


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
_FILLERS = _word_set("additional extra further more other each of the these those your")
# ...and words that come after it, or show that nothing was named.
_BREAKS = _word_set(
    "a about across after again all along alongside already also although always an and any "
    "apiece are around as aside at available away be because before behind below beside besides "
    "between beyond both bring but buy by called can closest collect completed cost costs "
    "currently do done down during each east either else every excluding finished first for from "
    "full gather get gets getting have he here however if in including inside instead into is it "
    "its just labelled left less like listed made make makes making marked may me more must near "
    "nearby nearest need needed needs next nor north not now of off on once only onto opposite "
    "or out over per plus possible required requires sell sells she shown since so south start "
    "started starts still stored such take takes than that the them then there they this through "
    "to together too total toward towards under unless until up us use uses using versus via was "
    "were west when where whereas which while whose will with within without yet you your"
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
_SKILL_FIRST = re.compile(rf"^\s*(?:{_SKILL})\b", re.IGNORECASE)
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
_BULLET = re.compile(r"\s*(?:[-*•+]|\d{1,2}[.)])\s")
_LIST_MARKER = re.compile(r"^\s*(?:[-*•]\s+)?\d{1,2}[.)]\s+")
_GAME_NAME = re.compile(r"\bRuneScape 3\b|\bRS3\b", re.IGNORECASE)


def find_claims(text: str) -> list[Claim]:
    """Every number in the text, spelled out or not, with what it seems to measure."""
    # The answer is shown as Markdown, where "&#49;4" reads as "14".
    text = unicodedata.normalize("NFKC", html.unescape(_CITATION.sub(" ", text)))
    text = text.replace("\N{FRACTION SLASH}", "/")  # what NFKC makes of "½"
    text = _GAME_NAME.sub("", re.sub(r"[*_`~]", "", text))
    text = _spelled_as_digits(text)
    claims: list[Claim] = []
    end = 0
    for match in _NUMBER.finditer(text):
        if _is_no_figure(match, text):
            continue
        claim = _claim(match, text)
        if claims:
            claims[-1], claim = _as_levels(
                claims[-1], text[end : match.start()], claim, text[match.end() :]
            )
        claims.append(claim)
        end = match.start() + len(match[0].rstrip(","))  # which "28, 35" has in the figure
    return claims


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
    if is_range and "level" in kinds and kinds <= {"level", "plain", "label"}:
        skill = earlier.skill or later.skill
        return Claim(earlier.value, "level", skill=skill), Claim(later.value, "level", skill=skill)
    if earlier.kind == "level" and later.is_bare:
        goes_on = _AND_SO_ON.fullmatch(between) or _WHAT_IT_TAKES.match(after)
        if goes_on or _HAS_INSTEAD.fullmatch(_SKILL_FIRST.sub("", between)):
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
    if not things and _PRICE_BEFORE.search(before):
        return Claim(value, "coins", tolerance=tolerance)
    if not things and (_LABEL_IF_BARE.search(before) or _is_in_brackets(before, after)):
        return Claim(value, "label")
    return Claim(value, "plain", tolerance=tolerance, things=things, where=_where(after))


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
    kept = takewhile(lambda word: word.lower().partition("-")[0] not in _BREAKS, words)
    return tuple(_singular(word) for word in kept)


def _singular(word: str) -> str:
    word = word.lower().replace("’", "'").removesuffix("'s").rstrip("'-")
    if word.endswith("ies") and len(word) > 4:
        return f"{word[:-3]}y"
    if word.endswith(("ches", "shes", "sses", "xes")):
        return word[:-2]
    return word[:-1] if word.endswith("s") and not word.endswith("ss") else word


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
