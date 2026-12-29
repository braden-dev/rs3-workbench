"""Checking a model's figures against the evidence it cites.

A price or level the model made up looks exactly like one it read. So every number in an answer
must appear in a card that the sentence cites, measuring the same thing: 14 gp doesn't support
"14 ore", nor do 14 bars. A sentence that fails, or that cites a card there isn't, is left out.
This errs towards leaving things out: the evidence cards are always shown and hold every figure
that is actually known.
"""

import html
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from fractions import Fraction
from itertools import takewhile
from typing import Literal

from rs3_workbench.core.skills import SKILLS, canonical_skill
from rs3_workbench.llm.tool_registry import EvidenceCard

Kind = Literal["plain", "coins", "level", "percent", "odds", "vague"]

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

    def is_backed_by(self, fact: "Claim") -> bool:
        if self.kind != fact.kind or self.kind == "vague":
            return False
        if abs(self.value - fact.value) > self.tolerance:
            return False
        if self.kind == "level":
            return self.skill in (None, fact.skill)
        if not self.things or not fact.things:
            return self.things == fact.things
        # "Two ore" and "two runite ore" both fit 2 × Runite ore. "Two runite bars" doesn't.
        return self.things[-1] == fact.things[-1] and {*self.things} <= {*fact.things}


@dataclass(frozen=True)
class GroundedAnswer:
    text: str
    # Ids the remaining text refers to, in order of appearance.
    cited: list[str]
    sentences_withheld: int


def ground(text: str, evidence: Iterable[EvidenceCard]) -> GroundedAnswer:
    """The answer without its unsupported figures and whatever cites unknown evidence."""
    facts = {card.id: _facts(card) for card in evidence}
    withheld = 0
    kept_blocks = []
    for block in re.split(r"\n\s*\n", text.strip()):
        nearby = _cited_ids(block)
        kept_lines = []
        for line in block.splitlines():
            kept = []
            marker = _LIST_MARKER.match(line)
            start = marker.end() if marker else 0
            for sentence in _SENTENCE_END.split(line[start:]):
                if _is_supported(sentence, _cited_ids(sentence), nearby, facts):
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
    sentence: str, own: list[str], nearby: list[str], facts: dict[str, list[Claim]]
) -> bool:
    if any(card_id not in facts for card_id in own):
        return False  # whatever it says, it says so on made-up authority
    claims = find_claims(sentence)
    if not claims:
        return True
    ids = own or nearby
    if any(card_id not in facts for card_id in ids):
        return False
    known = [fact for card_id in ids for fact in facts[card_id]]
    return all(any(claim.is_backed_by(fact) for fact in known) for claim in claims)


def _facts(card: EvidenceCard) -> list[Claim]:
    lines = [card.title, *card.facts]
    return [claim for line in lines for claim in find_claims(_STEP_ID.sub("", line))]


# ------------------------------------------------------------------------------ citations

_CITATION = re.compile(r"\[\s*(?P<ids>E\d+(?:\s*,\s*E\d+)*)\s*\]")
_STEP_ID = re.compile(r"\[step_id [^\]]*\]")
# A citation after the full stop still belongs to the sentence before it.
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?!\[\s*E\d)|(?<=[.!?]\])\s+")


def _cited_ids(text: str) -> list[str]:
    return [part.strip() for match in _CITATION.finditer(text) for part in match["ids"].split(",")]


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
    rf"(?:\b(?P<skill>{_SKILL})\s*(?:level|lvl)?|\b(?:level|lvl)s?)\s*(?:of|is|at|to|:)?\s*$",
    re.IGNORECASE,
)
# "75 Magic" is a level, but in "75 Magic logs" the skill's name is part of an item's.
_LEVEL_AFTER = re.compile(
    rf"^\s*(?:levels?\s*)?(?:in\s+|of\s+)?(?P<skill>{_SKILL})(?=\s*(?:$|[^\w\s]|"
    r"(?:levels?|and|or|to|is|are|for|but|with|before|required|needed|you|at|in|if|as)\b))",
    re.IGNORECASE,
)
_COINS_AFTER = re.compile(r"^\s*(?:gp|coins?|gold(?! \w*(?:bar|ore)))\b", re.IGNORECASE)
# "Costs 14" is about money even without a unit.
_PRICE_BEFORE = re.compile(
    r"\b(?:costs?|costing|priced?|prices|worth|pay|paying|paid|spend|spending"
    r"|(?:buy|buys|bought|sell|sells|sold|go|goes)\b[^.;:,\d]{0,40}\bfor)\b[^.;:,\d]{0,20}$",
    re.IGNORECASE,
)
_PERCENT_AFTER = re.compile(r"^\s*(?:%|per\s?cent\b)", re.IGNORECASE)
_LIST_MARKER = re.compile(r"^\s*(?:[-*•]\s+)?\d{1,2}[.)]\s+(?=\D)")
_GAME_NAME = re.compile(r"\bRuneScape 3\b|\bRS3\b", re.IGNORECASE)


def find_claims(text: str) -> list[Claim]:
    """Every number in the text, spelled out or not, with what it seems to measure."""
    # The answer is shown as Markdown, where "&#49;4" reads as "14".
    text = unicodedata.normalize("NFKC", html.unescape(_CITATION.sub(" ", text)))
    text = text.replace("\N{FRACTION SLASH}", "/")  # what NFKC makes of "½"
    text = _GAME_NAME.sub("", re.sub(r"[*_`~]", "", text))
    text = _spelled_as_digits(text)
    return [_claim(match, text) for match in _NUMBER.finditer(text)]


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
    things = _things_counted(before, after)
    if not things and _PRICE_BEFORE.search(before):
        return Claim(value, "coins", tolerance=tolerance)
    return Claim(value, "plain", tolerance=tolerance, things=things)


# ------------------------------------------------------------------------- what is counted


def _word_set(words: str) -> frozenset[str]:
    return frozenset(words.split())


_TIMES_AFTER = re.compile(r"^\s*[x×](?=\s)", re.IGNORECASE)
_TIMES_BEFORE = re.compile(r"\s*[(]?[x×]\s*$", re.IGNORECASE)
_WORD = r"[^\W\d_][\w'’-]*"
_WORDS_AFTER = re.compile(rf"^(?:\s+{_WORD})+")
_WORDS_BEFORE = re.compile(rf"(?:{_WORD}\s+)*{_WORD}$")
# Words that can stand between a number and what it counts...
_FILLERS = _word_set("additional extra further more other each of the these those your")
# ...and words that come after it, or show that nothing was named.
_BREAKS = _word_set(
    "a about after all also an and any are as at be because before below bring buy by can "
    "collect cost costs do done each either else every first for from full gather get gets "
    "getting have he here if in into is it its left less made make makes making may me more "
    "must need needed needs next nor not of on onto or out over per plus required requires "
    "sell sells she so take takes than that the them then there they this through to too "
    "total under until us use uses using via was were when where which while will with within "
    "without you your"
)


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


def _until_break(words: list[str]) -> tuple[str, ...]:
    kept = takewhile(lambda word: word.lower() not in _BREAKS, words)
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
_NOT_COUNTED = _word_set(
    "way option place method source thing reason alternative route approach possibility"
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
    things = _things_counted("", after)
    if not things:
        is_named = re.search(r"\bthe\s+$", before, re.IGNORECASE)
        return bool(_PRICE_BEFORE.search(before)) and not is_named
    return _NOT_COUNTED.isdisjoint(things)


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
