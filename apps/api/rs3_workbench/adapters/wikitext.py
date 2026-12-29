"""Just enough wikitext parsing for quick guides: templates, links, lists and headings."""

import re
from collections.abc import Collection, Iterator
from dataclasses import dataclass, field

_HEADING = re.compile(r"^(={2,6})\s*(.*?)\s*\1\s*$", re.MULTILINE)
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_REF = re.compile(r"<ref\b[^>]*/>|<ref\b[^>]*>.*?</ref>", re.DOTALL | re.IGNORECASE)
_BREAK = re.compile(r"<br\s*/?>", re.IGNORECASE)
_TAG = re.compile(r"</?[a-zA-Z][^>]*>")
_LINK = re.compile(r"\[\[([^\[\]|]+)(?:\|([^\[\]]*))?\]\]")
_EXTERNAL_LINK = re.compile(r"\[https?://\S+\s+([^\]]+)\]")
_NAMED_ARG = re.compile(r"^\s*([A-Za-z_][\w ]*?)\s*=(.*)$", re.DOTALL)
_HIDDEN_NAMESPACES = ("file:", "image:", "category:")


@dataclass
class Template:
    name: str
    positional: list[str] = field(default_factory=list)
    named: dict[str, str] = field(default_factory=dict)
    raw_body: str = ""

    @property
    def key(self) -> str:
        return self.name.casefold().replace("_", " ")


@dataclass(frozen=True)
class Section:
    title: str
    level: int
    body: str


def strip_comments(text: str) -> str:
    return _REF.sub("", _COMMENT.sub("", text))


def split_top_level(text: str, separator: str) -> list[str]:
    """Split on ``separator`` where it is not inside ``{{...}}`` or ``[[...]]``."""
    parts, depth, start, i = [], 0, 0, 0
    while i < len(text):
        pair = text[i : i + 2]
        if pair in ("{{", "[["):
            depth, i = depth + 1, i + 2
        elif pair in ("}}", "]]"):
            depth, i = max(0, depth - 1), i + 2
        elif depth == 0 and text.startswith(separator, i):
            parts.append(text[start:i])
            i += len(separator)
            start = i
        else:
            i += 1
    return [*parts, text[start:]]


def parse_template(source: str) -> Template:
    inner = source[2:-2]
    name, *args = split_top_level(inner, "|")
    template = Template(name.strip(), raw_body="|".join(args))
    for arg in args:
        if match := _NAMED_ARG.match(arg):
            template.named[match[1].strip().casefold()] = match[2].strip()
        else:
            template.positional.append(arg.strip())
    return template


def iter_templates(text: str) -> Iterator[tuple[int, int, Template]]:
    """Outermost templates with their ``[start, end)`` span. Unclosed braces are ignored."""
    i = 0
    while (start := text.find("{{", i)) != -1:
        depth, j = 0, start
        while j < len(text):
            pair = text[j : j + 2]
            if pair == "{{":
                depth, j = depth + 1, j + 2
            elif pair == "}}":
                depth, j = depth - 1, j + 2
                if depth == 0:
                    break
            else:
                j += 1
        if depth != 0:
            return
        yield start, j, parse_template(text[start:j])
        i = j


def find_template(text: str, name: str) -> Template | None:
    return next((t for _, _, t in iter_templates(text) if t.key == name.casefold()), None)


def split_sections(text: str) -> list[Section]:
    headings = list(_HEADING.finditer(text))
    sections = [Section("", 1, text[: headings[0].start()] if headings else text)]
    for index, match in enumerate(headings):
        end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
        sections.append(Section(plain_text(match[2]), len(match[1]), text[match.end() : end]))
    return sections


def _render_template(template: Template) -> str:
    args = template.positional
    match template.key:
        case "skillreq" | "scl" | "skillclickpic" if len(args) >= 2:
            return f"{args[1]} {args[0]}"
        case "floornumber" if args:
            return f"floor {args[0]}"
        case "fairycode" if args:
            return args[0].upper()
        case "plink" | "plinkp" | "plinkt" | "nocoins" | "coins" | "skillreq" | "scl" if args:
            return args[0]
        case _:
            return ""


def expand_templates(text: str) -> str:
    out, cursor = [], 0
    for start, end, template in iter_templates(text):
        out += [text[cursor:start], _render_template(template)]
        cursor = end
    return "".join([*out, text[cursor:]])


def targets(text: str, templates: Collection[str]) -> list[str]:
    """What the links and these templates point at, and which pages are shown as part of this one
    (``{{:Page}}``). As written, in order of appearance, however deep they are nested."""
    found = [(match.start(), match[1]) for match in _LINK.finditer(text)]
    waiting = [(0, text)]
    while waiting:
        offset, source = waiting.pop()
        for start, end, template in iter_templates(source):
            if template.name.startswith(":"):
                found.append((offset + start, template.name))
            elif template.key in templates:
                found += [(offset + start, argument) for argument in template.positional]
            waiting.append((offset + start + 2, source[start + 2 : end - 2]))
    return [target for _, target in sorted(found, key=lambda entry: entry[0])]


def page_title(target: str) -> str:
    """Canonical page title of a link target (MediaWiki ignores first-letter case)."""
    # A colon in front makes a link of what would otherwise be shown, such as a picture.
    title = " ".join(target.split("#", 1)[0].replace("_", " ").split()).lstrip(": ")
    return title[:1].upper() + title[1:]


def links(text: str) -> list[tuple[str, str]]:
    """``(page title, label)`` for each article link, in order, without duplicates."""
    found: dict[str, str] = {}
    for match in _LINK.finditer(text):
        target = match[1].strip()
        if target.startswith(("#", "..", "/")) or target.casefold().startswith(_HIDDEN_NAMESPACES):
            continue
        if title := page_title(target):
            found.setdefault(title, plain_text(match[2] or target))
    return list(found.items())


def plain_text(text: str) -> str:
    text = expand_templates(strip_comments(text))

    def label(match: re.Match[str]) -> str:
        if match[1].strip().casefold().startswith(_HIDDEN_NAMESPACES):
            return ""
        return match[2] if match[2] else match[1]

    text = _EXTERNAL_LINK.sub(r"\1", _LINK.sub(label, text))
    text = _TAG.sub("", _BREAK.sub(" ", text)).replace("'''", "").replace("''", "")
    return re.sub(r"\s+([.,;:!?])", r"\1", " ".join(text.split()))


# Gallery rows use the same options as file links, but neither the brackets nor the
# namespace is compulsory. Keep the whole gallery on its checklist line.
_GALLERY = re.compile(r"<gallery\b[^>]*>(.*?)</gallery\s*>", re.I | re.S)
_FILE = re.compile(r"\[\[\s*(?:file|image)\s*:\s*((?:[^\[\]]|\[\[[^\[\]]*\]\])*)\]\]", re.I)
_SIZE = re.compile(r"(\d{0,5})(?:x(\d{1,5}))?\s*px", re.I)
_DECORATION = re.compile(r"\b(?:icons?|chatheads?|badges?)\b", re.I)
_OPTIONS = {
    "thumb",
    "thumbnail",
    "frame",
    "framed",
    "frameless",
    "border",
    "left",
    "right",
    "center",
    "centre",
    "none",
    "upright",
    "baseline",
    "middle",
    "top",
    "bottom",
    "text-top",
}


def expand_galleries(text: str) -> str:
    def links_for(match: re.Match[str]) -> str:
        links = []
        for line in match[1].splitlines():
            entry = re.sub(r"^(?:file|image)\s*:", "", line.strip(), flags=re.I)
            if entry:
                links.append(f"[[File:{entry}]]")
        return " ".join(links)

    return _GALLERY.sub(links_for, text)


def take_images(text: str) -> tuple[str, list[tuple[str, str]]]:
    """Remove embedded files, keeping only reference pictures and plain captions."""
    images: list[tuple[str, str]] = []

    def collect(match: re.Match[str]) -> str:
        file, *options = (part.strip() for part in split_top_level(match[1], "|"))
        if (
            len(file) > 255
            or not re.fullmatch(
                r"[^\x00-\x1f\x7f/\\:#?%<>|{}\[\]]+\.(?:png|jpe?g|gif|webp|svg)", file, re.I
            )
            or _DECORATION.search(file.replace("_", " "))
        ):
            return ""
        caption = ""
        linked = sized = False
        for part in options:
            if size := _SIZE.fullmatch(part):
                if int(size[1] or size[2] or 0) <= 32:
                    return ""
                sized = True
            elif _NAMED_ARG.match(part):
                linked |= part.partition("=")[0].strip().casefold() == "link"
            elif part.casefold() not in _OPTIONS:
                caption = plain_text(part)[:300]
        if not linked or sized or caption:
            images.append((file, caption))
        return ""

    return _FILE.sub(collect, text), images
