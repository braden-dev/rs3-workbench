"""What the wiki says about where something is and what it takes to get it.

Both are written by hand, for people: "Western [[Amberfell]]", "Partial completion of
[[File:Regicide icon.png|link=Regicide]] [[Regicide]]", or ``{{QuestIcon|Regicide}}`` in a page's
own text. Only what is certain is read as a place that something is *in*, or as a quest or a
level. The rest is kept as the words it is written in.
"""

import html
import re
from collections.abc import Callable
from dataclasses import dataclass

from rs3_workbench.adapters import wikitext
from rs3_workbench.core.requirements import Need
from rs3_workbench.core.skills import canonical_skill

# ------------------------------------------------------------------------------ places

# "1st floor[UK]2nd floor[US]": both are in the page, and one of them is hidden.
_US_FLOOR = re.compile(
    r'<span class="floornumber-us[^"]*">.*?&#93;</sup></span>|&#91;.*?&#93;', re.DOTALL
)
_LIST_ENTRY = re.compile(r"</li>\s*<li>", re.IGNORECASE)
_COMPASS = r"(?:north|south|east|west)(?:-?(?:north|south|east|west))?"
# Before a name, these say that it is somewhere else.
_NOT_IN = re.compile(
    rf"\b(?:{_COMPASS}|outside|front|left|right|source)\s+(?:side\s+)?of\b"
    r"|\b(?:near|outside|between|by|beside|behind|off|above|opposite|around|beyond|past"
    r"|next to|close to|point where|likely)\b",
    re.IGNORECASE,
)
# Unless they go on like this: "the north-west of", "in the south-east corner of".
_PART_OF = re.compile(
    rf"\b(?:in|at|on) the {_COMPASS}(?:\s+(?:corner|part|side|end|section))?\s+of\b"
    rf"|\b{_COMPASS}(?:ern)?\s+(?:corner|part|side|end|section|wing|half)\s+of\b",
    re.IGNORECASE,
)
_MAX_PLACE_NAME = 48
_NOWHERE = frozenset({"", "n/a", "none", "varies", "unknown", "various", "official site", "no"})


@dataclass(frozen=True)
class PlaceRef:
    """Where something is said to be."""

    text: str
    # The closest place that is named, if any is.
    page: str | None = None
    # Whether it is in there, not just near it.
    is_inside: bool = False


def parse_place(source: str | None) -> PlaceRef:
    source = _US_FLOOR.sub("", source or "")
    text = html.unescape(wikitext.plain_text(_LIST_ENTRY.sub("; ", source))).replace("\xa0", " ")
    text = " ".join(text.split()).strip(" ,-").replace("floor floor", "floor")
    if text.casefold() in _NOWHERE:
        return PlaceRef("")
    places = wikitext.links(source)
    if not places:
        is_name = len(text) <= _MAX_PLACE_NAME and not _is_elsewhere(text)
        # "Falador, 1st floor"
        page = wikitext.page_title(text.split(",")[0].split(" (")[0]) if is_name else None
        return PlaceRef(text, page, is_name)
    before = wikitext.plain_text(source[: source.index("[[")])
    # "[[Wilderness]] - [[Lava Maze]]" goes from the largest to the smallest, and any other way of
    # writing it, such as "[[Amlodd district]] of [[Prifddinas]]", the other way around.
    is_descending = re.search(r"\]\]\s+[-–]\s+\[\[", source) is not None
    page = places[-1 if is_descending else 0][0]
    # "[[Menaphos]], [[Catherby]], [[Oo'glog]]": a branch in each, so it isn't just in the first.
    is_everywhere = len(places) > 2 and not is_descending
    return PlaceRef(text, page, not is_everywhere and not _is_elsewhere(before))


def _is_elsewhere(text: str) -> bool:
    return _NOT_IN.search(_PART_OF.sub("", text)) is not None


# ------------------------------------------------------------------------------ requirements

_NOTHING = frozenset({"", "none", "no", "nil", "n/a", "nothing", "unknown", "varies"})
_SKILL_SPAN = re.compile(
    r'<span class="skillreq" data-skill="([^"]+)" data-level="(\d+)"[^>]*>.*?</span>', re.DOTALL
)
_SKILL_LINK = re.compile(r"\b(\d{1,3})\s*(?:\[\[File:[^\]]*\]\]\s*)?\[\[(\w+)(?:\|[^\]]*)?\]\]")
_ICON = re.compile(r"\[\[(?:File|Image):([^|\]]*)(?:\|[^\]]*)?\]\]", re.IGNORECASE)
_ICON_LINK = re.compile(r"\|\s*link=([^|\]]+)")
# The icons of what isn't a quest.
_ACHIEVEMENT_ICON = re.compile(r"achievement|\btasks?\b", re.IGNORECASE)
_LINK = re.compile(r"\[\[([^\[\]|]+)(?:\|([^\[\]]*))?\]\]")
_SUP = re.compile(r"<sup\b.*?</sup>", re.DOTALL | re.IGNORECASE)
_BREAK = re.compile(r"<br\s*/?>|</li>|<li>|</div>", re.IGNORECASE)
_TAG = re.compile(r"</?[a-zA-Z][^>]*>")
_MARK = re.compile("\x00(\\d+)\x00")
_CLAUSE = re.compile(r"\n|[;,&]|\s\+\s|\band\b", re.IGNORECASE)
# All that may be said about a quest for it to be the quest that is asked for.
_ABOUT_QUESTS = re.compile(
    r"\b(?:(?:partial(?:ly)?|full|in|the|at|least)\s+)*"
    r"(?:completion|completed?|completing|progress|partial(?:ly)?|started?|starting|beginning"
    r"|during|after|quest|miniquest|requires?|required|of|the|only)\b",
    re.IGNORECASE,
)
_SKILL_TEMPLATES = frozenset({"skillreq", "scl", "skillclickpic", "scm"})


def parse_needs(source: str | None) -> list[Need]:
    """Each quest and skill that is asked for, and what else is in the wiki's own words."""
    marks: list[Need] = []

    def mark(need: Need) -> str:
        marks.append(need)
        return f"\x00{len(marks) - 1}\x00"

    text = _mark_all(_expand(source or "", mark), mark)
    needs: list[Need] = []
    stage = None
    for clause in _CLAUSE.split(text):
        found = [marks[int(match)] for match in _MARK.findall(clause)]
        words = " ".join(_MARK.sub(" ", clause).split()).strip(" *•:.()")
        if not found and (words.casefold() in _NOTHING or words.casefold().startswith("no ")):
            continue
        plain = _MARK.sub(lambda match: marks[int(match[1])].text, clause)
        plain = " ".join(plain.split()).strip(" *•:.")
        if not found or re.search(r"\bor\b|/", words):
            needs.append(Need(kind="other", name=plain))
            continue
        # "Partial completion of A and B" is partial for both.
        is_bare = not words
        stage = stage if is_bare and stage else _stage(words)
        others = [need for need in found if need.kind != "skill"]
        if len(others) < len(found):
            # What comes after a level says what it is for: "33 Magic for Telekinetic Grab".
            needs += [need for need in found if need.kind == "skill"]
        elif _ABOUT_QUESTS.sub("", words).strip(" ()-–"):
            needs.append(Need(kind="other", name=plain))
        else:
            needs += [
                need.model_copy(update={"stage": stage}) if need.kind == "quest" else need
                for need in others
            ]
    return list({need.model_dump_json(): need for need in needs}.values())


def _expand(source: str, mark: Callable[[Need], str]) -> str:
    """Templates, which are in the text of a page but not in what the wiki makes of it."""
    text = wikitext.strip_comments(source)
    out, cursor = [], 0
    for start, end, template in wikitext.iter_templates(text):
        out.append(text[cursor:start])
        cursor = end
        args = [wikitext.plain_text(argument) for argument in template.positional]
        if template.key == "questicon" and args:
            out.append(mark(Need(kind="quest", name=wikitext.page_title(args[0]))))
        elif template.key in _SKILL_TEMPLATES and len(args) > 1 and args[1].isdigit():
            if name := canonical_skill(args[0]):
                out.append(mark(Need(kind="skill", name=name, level=int(args[1]))))
        elif args:
            out.append(mark(Need(kind="other", name=args[0])))
    return "".join([*out, text[cursor:]])


def _mark_all(text: str, mark: Callable[[Need], str]) -> str:
    def skill(name: str, level: str) -> str | None:
        known = canonical_skill(name)
        return mark(Need(kind="skill", name=known, level=int(level))) if known else None

    text = html.unescape(_SUP.sub("", text)).replace("\xa0", " ")
    text = _SKILL_SPAN.sub(lambda match: skill(match[1], match[2]) or match[0], text)
    text = _SKILL_LINK.sub(lambda match: skill(match[2], match[1]) or match[0], text)
    not_quests = {
        wikitext.page_title(target[1])
        for icon in _ICON.finditer(text)
        if _ACHIEVEMENT_ICON.search(icon[1]) and (target := _ICON_LINK.search(icon[0]))
    }
    text = _ICON.sub(" ", text)

    def link(match: re.Match[str]) -> str:
        page, label = wikitext.page_title(match[1]), (match[2] or match[1]).strip()
        is_quest = page not in not_quests and "achievements" not in page.casefold()
        return mark(Need(kind="quest" if is_quest else "other", name=page if is_quest else label))

    return _TAG.sub("", _BREAK.sub("\n", _LINK.sub(link, text)))


def _stage(words: str) -> str:
    words = words.casefold()
    if "during" in words:
        return "during"
    if "partial" in words or "in progress" in words or "beginning" in words:
        return "partial"
    return "started" if "start" in words else "completed"
