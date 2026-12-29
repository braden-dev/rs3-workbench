"""Read only the string tables used by Module:Questreq/data. Never evaluate Lua."""

import re
from typing import Literal, NamedTuple

from rs3_workbench.adapters.wikitext import plain_text

MODULE = "Module:Questreq/data"
_OPTIONAL = ("Follows:", "Full:", "Suggests:")
_TOKEN = re.compile(r"""\s+|--[^\n]*|"(?:[^"\\\r\n]|\\["'\\])*"|'(?:[^'\\\r\n]|\\["'\\])*'|\w+|.""")


class Prerequisite(NamedTuple):
    page: str
    kind: Literal["quest", "partial_quest", "misc"]
    target: str
    text: str
    position: int


def parse_prerequisites(source: str) -> list[Prerequisite]:
    """Accept local quests = { ["title"] = {"other", ...}, ... } return quests.

    A syntax change must not silently replace the saved graph with a partial one.
    """
    try:
        source.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("Invalid UTF-8 in quest prerequisite module") from exc
    tokens = iter(t for t in _TOKEN.findall(source) if not t.isspace() and not t.startswith("--"))
    current = next(tokens, None)

    def take(*expected: str) -> str:
        nonlocal current
        token = current
        if token is None or (expected and token not in expected):
            raise ValueError("Unexpected quest prerequisite table syntax")
        current = next(tokens, None)
        return token

    def string() -> str:
        token = take()
        if len(token) < 3 or token[0] not in ("'", '"') or not token[1:-1].strip():
            raise ValueError("Expected a nonempty quest prerequisite string")
        return re.sub(r"\\(.)", r"\1", token[1:-1]).strip()

    if current == "local":
        take("local")
        take("quests")
        take("=")
        named = True
    else:
        take("return")
        named = False
    take("{")
    seen = set()
    rows = []
    while current != "}":
        take("[")
        page = string()
        if page.casefold() in seen:
            raise ValueError("Repeated quest prerequisite table key")
        seen.add(page.casefold())
        take("]")
        take("=")
        take("{")
        position = 0
        while current != "}":
            value = string()
            if not page.startswith(_OPTIONAL) and not value.startswith(_OPTIONAL):
                rows.append(_entry(page, value, position))
            position += 1
            if current != "}":
                take(",", ";")
        take("}")
        if current != "}":
            take(",", ";")
    take("}")
    if named:
        take("return")
        take("quests")
    if current is not None or not rows:
        raise ValueError("Unexpected or empty quest prerequisite module")
    return rows


def _entry(page: str, value: str, position: int) -> Prerequisite:
    if value.startswith("Misc:"):
        text = plain_text(value.removeprefix("Misc:")).strip()
        if not text:
            raise ValueError("Empty miscellaneous prerequisite")
        return Prerequisite(page, "misc", "", text, position)
    target = value.removeprefix("Partial:").strip()
    if not target:
        raise ValueError("Empty quest prerequisite")
    kind = "partial_quest" if value.startswith("Partial:") else "quest"
    return Prerequisite(page, kind, target, value, position)
