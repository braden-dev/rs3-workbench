"""What a sanitised wiki article says, as lines of plain text that make sense by themselves.

This is what the AI reads, and what its figures are checked against. So a row of a table names
its columns, and a number stays with what it counts: "6 × Maple plank", not "6" in a corner.
"""

import re
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass

from lxml import etree

from rs3_workbench.adapters.wiki_html import ID_PREFIX, clip, parse_html
from rs3_workbench.adapters.wiki_pages import WikiSection
from rs3_workbench.adapters.wiki_places import clear
from rs3_workbench.core.skills import canonical_skill

MAX_LEAD_BLOCKS = 5
# All that the AI is given of an introduction or of a section, whatever it is made of: the title,
# notes at the top and lists of headings are in this too. See ``size_of``.
MAX_LEAD_CHARS = 1_800
MAX_SECTION_CHARS = 2_800
# And how much of that those may take.
MAX_NOTES_CHARS = 300
MAX_HEADINGS_CHARS = 600
# A line is shown as "- ", the text and a line break.
_LINE_MARKS = 3
# No less of a line is worth starting on.
_MIN_LINE_CHARS = 60
# Nobody's table is wider, and a cell can claim to be any width.
_MAX_COLUMNS = 40

INTRODUCTION = "intro"
# "#Access_2", or a line with "[section #Access_2]" in it, as a list of sections has them.
_AN_ANCHOR = re.compile(r"^(?:.*\[section )?#(?P<anchor>[^\]]+)\]?$")
_MEANS_INTRODUCTION = frozenset({"introduction", "lead", "overview", "summary", "top", "start"})

_HEADINGS = {f"h{level}": level for level in range(1, 7)}
_LISTS = frozenset({"ul", "ol"})
_ONE_LINE = frozenset({"p", "pre", "dt", "dd", "caption", "summary"})
_CONTAINERS = frozenset({"html", "body", "div", "blockquote", "dl", "details", "hr"})
_NOT_READ = frozenset({"figure"})
_NOT_READ_CLASSES = frozenset({"messagebox", "references", "thumb"})
# Where one of these ends, the line goes on with a comma, or only with a space.
_COMMA_AFTER = frozenset({"li", "br", "tr"})
_SPACE_AFTER = frozenset({"td", "th", "p", "div", "dt", "dd", "table", "figure"})

_HAS_WORD = re.compile(r"[^\W\d_]{2}")
# "(b)" for a level that can be boosted, "(tb)" for a tool that fits on the tool belt.
_MARK = re.compile(r"\s*[\[(][^\])]{0,3}[\])]\s*")
_FIGURE = re.compile(r"\d[\d,.]*")
_QUANTITY = re.compile(r"quantity|qty|amount", re.IGNORECASE)
_LEVEL = re.compile(r"level|lvl", re.IGNORECASE)
_EXPERIENCE = re.compile(r"\b(xp|exp|experience)\b", re.IGNORECASE)
_PRICE = re.compile(r"\b(cost|price|value)\b", re.IGNORECASE)


@dataclass(frozen=True)
class _Heading:
    level: int
    # As ``WikiSection.anchor`` has it. Empty if it has none.
    anchor: str
    text: str


@dataclass(frozen=True)
class _Block:
    lines: list[str]
    # "For the canoe stations in Misthalin, see …": about the page, not its subject.
    is_note: bool = False
    is_table: bool = False


@dataclass(frozen=True)
class SectionText:
    lines: list[str]
    # What to ask for next, if this is not all of it. Otherwise empty.
    goes_on: str = ""


@dataclass(frozen=True)
class Introduction:
    # The first paragraph, for people. The rest is for the AI.
    summary: str
    lines: list[str]


# ------------------------------------------------------------------------ parts of a page


def read_introduction(source: str, max_chars: int = MAX_LEAD_CHARS) -> Introduction:
    """What comes before the first heading, lists included, without the box beside it."""
    notes: list[str] = []
    blocks: list[_Block] = []
    for part in _parts(source):
        if isinstance(part, _Heading):
            break
        if part.is_note:
            notes += part.lines
        elif not part.is_table and len(blocks) < MAX_LEAD_BLOCKS:
            blocks.append(part)
    notes = take(notes, min(MAX_NOTES_CHARS, max_chars))[0]
    rest = max_chars - size_of(notes)
    lines, _ = take([line for block in blocks for line in block.lines], rest)
    return Introduction(lines[0] if lines else "", [*lines, *notes])


def read_section(
    source: str, section: WikiSection, max_chars: int = MAX_SECTION_CHARS
) -> SectionText | None:
    """All that is below a heading, up to the next one that is no part of it. None if the article
    doesn't have the heading after all."""
    parts = list(_parts(source))
    headings = [(at, part) for at, part in enumerate(parts) if isinstance(part, _Heading)]
    start = next((at for at, h in headings if h.anchor == section.anchor), None)
    if start is None:
        same = [at for at, h in headings if _key(h.text) == _key(section.line)]
        if len(same) != 1:
            return None
        (start,) = same
    level = next(h.level for at, h in headings if at == start)
    end = next((at for at, h in headings if at > start and h.level <= level), len(parts))
    lines: list[str] = []
    for part in parts[start + 1 : end]:
        lines += [f"{part.text}:"] if isinstance(part, _Heading) else part.lines
    kept, is_cut = take(lines, max_chars)
    if not is_cut:
        return SectionText(kept)
    parts = [h.text for at, h in headings if start < at < end]
    named = f". Its parts can be read by name: {name_all(parts)}" if parts else ""
    goes_on = f"(The section goes on{named})"
    return SectionText(take(lines, max_chars - size_of([goes_on]))[0], goes_on)


def find_section(sections: Sequence[WikiSection], wanted: str) -> list[WikiSection]:
    """The one that this names, by its heading or, to be exact, its anchor. If it could be any of
    several, all of those. Nothing for the introduction, too; see ``is_introduction``."""
    wanted = wanted.strip()
    if (named := _AN_ANCHOR.search(wanted)) and (
        found := [s for s in sections if s.anchor == named["anchor"]]
    ):
        return found
    key = _key(wanted)
    exact: tuple[Callable[[WikiSection], bool], ...] = (
        lambda s: s.line.casefold() == wanted.casefold(),
        lambda s: s.anchor == wanted,
        lambda s: _key(s.line) == key,
        lambda s: _key(s.anchor) == key,
    )
    for is_it in exact if key else ():
        if found := [section for section in sections if is_it(section)]:
            return found
    if len(key) < 3:
        return []
    # "Canoe" is in "Canoe stations", and "the Access section" has "Access" in it.
    if within := [s for s in sections if key in _key(s.line)]:
        return within
    around = [s for s in sections if f" {_key(s.line)} " in f" {key} "]
    names = {_key(s.line) for s in around}
    # Of "Farming" and "Farming training", the second is meant.
    return [s for s in around if not any(_key(s.line) in name for name in names - {_key(s.line)})]


def is_introduction(sections: Iterable[WikiSection], wanted: str) -> bool:
    key = _key(wanted)
    is_heading = any(_key(section.line) == key for section in sections)
    return key == INTRODUCTION or (key in _MEANS_INTRODUCTION and not is_heading)


def _key(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", text.casefold().replace("'", "").replace("’", "")))


def size_of(lines: Iterable[str]) -> int:
    """How long these are once they are listed for the AI."""
    return sum(len(line) + _LINE_MARKS for line in lines)


def name_all(names: Iterable[str], length: int = MAX_HEADINGS_CHARS) -> str:
    """These, separated by commas, or as many of them as fit."""
    kept: list[str] = []
    for name in names:
        if len(name) + 2 > length:
            return ", ".join([*kept, "and others"])
        kept.append(name)
        length -= len(name) + 2
    return ", ".join(kept)


def take(lines: Iterable[str], length: int) -> tuple[list[str], bool]:
    """As many lines as fit, the last one cut short if need be, and whether that is not all."""
    kept: list[str] = []
    for line in lines:
        if size_of([line]) > length:
            if length >= _MIN_LINE_CHARS:
                kept.append(clip(line, length - _LINE_MARKS))
            return kept, True
        kept.append(line)
        length -= size_of([line])
    return kept, False


# ------------------------------------------------------------------------------- its lines


def _parts(source: str) -> Iterator[_Heading | _Block]:
    """Headings and what is between them, in order. No recursion, however deep the page nests."""
    if (root := parse_html(source)) is None:
        return
    clear(root)
    loose: list[str] = []  # text that is in no paragraph

    def flush() -> Iterator[_Block]:
        text = _tidy("".join(loose))
        loose.clear()
        if _HAS_WORD.search(text):
            yield _Block([text])

    walk = etree.iterwalk(root, events=("start", "end"))
    for event, node in walk:
        tag, classes = node.tag, frozenset((node.get("class") or "").split())
        if event == "end":
            if tag in _CONTAINERS:
                yield from flush()
            loose.append(node.tail or "")
            continue
        block: _Heading | _Block | None = None
        if tag in _NOT_READ or not _NOT_READ_CLASSES.isdisjoint(classes):
            pass
        elif tag in _HEADINGS:
            anchor = next((n.get("id") for n in node.iter() if n.get("id")), "")
            block = _Heading(_HEADINGS[tag], anchor.removeprefix(ID_PREFIX), _line(node))
        elif "hatnote" in classes:
            block = _Block([_line(node)], is_note=True)
        elif tag in _LISTS:
            block = _Block(_list_lines(node))
        elif tag == "table":
            block = _Block(_table_lines(node), is_table=True)
        elif tag in _ONE_LINE:
            block = _Block([line] if _HAS_WORD.search(line := _line(node)) else [])
        else:
            if tag in _CONTAINERS:
                yield from flush()
            loose.append(", " if tag == "br" else node.text or "")
            continue
        walk.skip_subtree()
        yield from flush()
        if isinstance(block, _Heading) or (block and block.lines):
            yield block


def _line(node: etree._Element, without: frozenset[str] = frozenset()) -> str:
    """All of the text in it as one line. ``without`` leaves out what is in these tags."""
    parts: list[str] = []
    walk = etree.iterwalk(node, events=("start", "end"))
    for event, child in walk:
        if event == "start":
            is_mark = child.tag == "sup" and _MARK.fullmatch("".join(child.itertext()))
            if child is not node and (child.tag in without or is_mark):
                walk.skip_subtree()
            else:
                parts.append(", " if child.tag in _LISTS and child is not node else "")
                parts.append(child.text or "")
        elif child is not node:
            if child.tag in _COMMA_AFTER:
                parts.append(", ")
            elif child.tag in _SPACE_AFTER:
                parts.append(" ")
            parts.append(child.tail or "")
    text = _tidy("".join(parts))
    # A picture of a hammer stands for its name, if nothing else says so.
    return text if _HAS_WORD.search(text) else _tidy(f"{text} {_pictured(node)}")


def _pictured(node: etree._Element) -> str:
    names = [
        link.get("title") or ""
        for link in node.iter("a")
        if link.find(".//img") is not None and not "".join(link.itertext()).strip()
    ]
    return ", ".join(dict.fromkeys(name for name in names if name))


def _tidy(text: str) -> str:
    text = " ".join(text.split())
    text = re.sub(r"\(\s+", "(", re.sub(r"\s+([,.;:)])", r"\1", text))
    text = re.sub(r",\s*(?=\()", " ", re.sub(r"([,.;:])(?:\s*,)+", r"\1", text))
    return re.sub(r"\s*\(\W*\)", "", text).strip(" ,")


def _list_lines(node: etree._Element) -> list[str]:
    """A line for each item, those of a list within a list with a dash before them."""
    lines = []
    for item in node.iter("li"):
        depth = sum(1 for above in item.iterancestors("li") if node in above.iterancestors())
        if _HAS_WORD.search(line := _line(item, _LISTS)):
            lines.append(f"{'– ' if depth else ''}{line}")
    return lines


# ------------------------------------------------------------------------------- tables


def _table_lines(table: etree._Element) -> list[str]:
    """A line for each row, with the name of its column before each value."""
    lines: list[str] = []
    headers: dict[int, str] = {}
    # Cells that reach down into the next rows: by column, how many more, and what they say.
    hanging: dict[int, tuple[int, str]] = {}
    for row in table.iter("tr"):
        if next(row.iterancestors("table")) is not table:
            continue
        cells = [cell for cell in row if cell.tag in ("td", "th")]
        placed, hanging = _place(cells, hanging)
        if not cells:
            continue
        if all(cell.tag == "th" for cell in cells):
            texts = {column: text for column, text, _ in placed if text}
            if len(cells) > 1:
                headers = {
                    column + offset: text
                    for column, text, width in placed
                    for offset in range(width)
                }
            else:  # a title across the table
                headers = {}
                lines += [f"{text}:" for text in texts.values()]
            continue
        if line := _row_line([(headers.get(column, ""), text) for column, text, _ in placed]):
            lines.append(line)
    return lines


def _place(
    cells: list[etree._Element], hanging: dict[int, tuple[int, str]]
) -> tuple[list[tuple[int, str, int]], dict[int, tuple[int, str]]]:
    """The column, text and width of every cell in a row, and what hangs into the next one."""
    placed: list[tuple[int, str, int]] = []
    following: dict[int, tuple[int, str]] = {}
    waiting, column = list(cells), 0
    while column < _MAX_COLUMNS and (waiting or any(at >= column for at in hanging)):
        if column in hanging:
            rows, text = hanging[column]
            placed.append((column, text, 1))
            if rows > 1:
                following[column] = (rows - 1, text)
            column += 1
            continue
        if not waiting:
            column += 1
            continue
        cell = waiting.pop(0)
        text = _line(cell)
        width = min(_span(cell, "colspan"), _MAX_COLUMNS - column)
        placed.append((column, text, width))
        if (rows := _span(cell, "rowspan")) > 1:
            following[column] = (rows - 1, text)
        column += width
    return placed, following


def _span(cell: etree._Element, name: str) -> int:
    value = cell.get(name) or ""
    return max(int(value), 1) if re.fullmatch(r"\d{1,3}", value) else 1


def _row_line(cells: list[tuple[str, str]]) -> str:
    named: list[tuple[str, str]] = []
    for header, text in cells:
        # A picture, and then its name.
        if named and named[-1][1] == text and named[-1][0] in ("", header):
            named.pop()
        if text:
            named.append((header, text))
    if len(named) == 2 and not named[0][0] and not named[1][0]:
        return f"{named[0][1]}: {named[1][1]}"
    said: list[tuple[str, str]] = []
    for header, text in named:
        is_figure = _FIGURE.fullmatch(text) is not None
        if is_figure and _LEVEL.fullmatch(header):
            skill = next((i for i, (_, t) in enumerate(said) if canonical_skill(t)), None)
            if skill is not None:
                said[skill] = (said[skill][0], f"{text} {said[skill][1]}")
                continue
        elif is_figure and said and _QUANTITY.fullmatch(header):
            said[0] = (said[0][0], f"{text} × {said[0][1]}")
            continue
        elif is_figure and _PRICE.search(header):
            text = f"{text} coins"
        elif _EXPERIENCE.search(header) and text[:1].isdigit() and not _EXPERIENCE.search(text):
            # "100" with a picture of the skill isn't level 100.
            text = f"{text} XP"
        said.append((header, text))
    return "; ".join(f"{header}: {text}" if header else text for header, text in said)
