"""Where a wiki page says that its subject is: the maps on it, its picture and a line about it.

As with ``wiki_html.py``, anyone can edit what is read here. Only plain text, numbers within
bounds and addresses of the wiki's own pictures come out of it, and only so many of each.
"""

import asyncio
import json
import math
import re
from collections import Counter
from collections.abc import Iterable, Iterator
from copy import deepcopy
from typing import Any, Literal
from urllib.parse import unquote, urlsplit, urlunsplit

from lxml import etree
from pydantic import BaseModel, Field

from rs3_workbench.adapters.wiki_html import (
    MAX_ARTICLE_CHARS,
    NO_SUCH_PAGE,
    WIKI_HOST,
    clip,
    image_url,
    linked_page,
    parse_html,
    plain_text,
)
from rs3_workbench.adapters.wiki_http import PoliteClient
from rs3_workbench.core.maps import MAX_MAP_ID, PRIFDDINAS, SURFACE, WORLD, Coords, surface_square
from rs3_workbench.core.view import View
from rs3_workbench.errors import NotFoundError, UpstreamError

# Bump whenever something else comes out of the same page: what an earlier version made of it is
# then never served again.
PLACE_VERSION = 1

MAX_SPOTS = 24
MAX_CHOICES = 8
MAX_POINTS = 40
MAX_POLYGONS = 12
MAX_VERTICES = 64
MAX_SUMMARY_CHARS = 200
_MAX_LABEL_CHARS = 60
_MAX_LOCATION_CHARS = 160
_LARGE_PX = 800

# No square is further out than this, and nothing that is drawn around on a map is this wide: to
# darken all but a building, the wiki draws an outline around the whole world.
_MAX_COORD = 20_000
_WORLD_WIDE = 2_000
# As far apart as two pages, or two people measuring the same place, can put it.
_SAME_SPOT = 3
_DEFAULT_FRAME_PX = 300

_VERSION = re.compile(r"maps\.runescape\.wiki/rs/versions/(\d{4}-\d{2}-\d{2})/")
_NUMBER = re.compile(r"-?\d{1,6}(\.\d{1,6})?")
_WORD = re.compile(r"[^\W\d_]{3}")
_SENTENCE_END = re.compile(
    r"(?<!\b[A-Z])(?<!\bMr)(?<!\bMrs)(?<!\bDr)(?<!\bSt)[.!?][\"'”’)]*(?=\s+[\"'“‘(]?[A-Z0-9])"
)
_MAP_LINK_TEXT = re.compile(r"(click to )?(show|view|see)( on)?( the)? map", re.IGNORECASE)
_SAYS_NOTHING = re.compile(
    r"(\?.*|see .*|n/?a|none|various|varies|unknown|multiple)\W*", re.IGNORECASE
)
_NOT_ARTICLES = re.compile(
    r"(calculator|category|file|forum|guide|help|map|mediawiki|module|property|runescape|special"
    r"|talk|template|transcript|update|user)( talk)?:",
    re.IGNORECASE,
)


class PlaceChoice(BaseModel):
    title: str
    page: str
    description: str = ""


class Spot(View):
    label: str
    x: float
    y: float
    plane: int = Field(default=0, ge=0, le=3)
    map_id: int = SURFACE
    zoom: int = Field(default=2, ge=-2, le=3)
    # What the wiki marks on its map of it: people, rocks and such, and the outlines of buildings.
    points: list[tuple[float, float]] = Field(default_factory=list)
    polygons: list[list[tuple[float, float]]] = Field(default_factory=list)

    @property
    def coords(self) -> Coords:
        return Coords(x=self.x, y=self.y, plane=self.plane, map_id=self.map_id)


class WikiPlace(BaseModel):
    title: str
    page: str
    page_id: int | None = None
    revid: int | None = None
    # "not_found" also for what is no longer in the game.
    kind: Literal["place", "disambiguation", "not_found"] = "place"
    summary: str = ""
    # As large as on the page itself, and to look at up close.
    image_url: str | None = None
    image_large_url: str | None = None
    image_alt: str = ""
    location_text: str = ""
    # Of the map tiles. None if no map on the page says.
    map_version: str | None = None
    spots: list[Spot] = Field(default_factory=list)
    # Other pages, one of which may be what was meant.
    choices: list[PlaceChoice] = Field(default_factory=list)


async def fetch_place(client: PoliteClient, title: str) -> WikiPlace:
    """What the page says of where it is, following a redirect."""
    missing: UpstreamError | None = None
    for name in _names_for(title):
        try:
            payload = await client.wiki(
                {
                    "action": "parse",
                    "page": name,
                    "prop": "text|jsconfigvars|displaytitle|revid",
                    "disableeditsection": 1,
                    "redirects": 1,
                }
            )
        except UpstreamError as exc:
            if exc.details.get("wiki_code") not in NO_SUCH_PAGE:
                raise
            missing = exc
        else:
            return await asyncio.to_thread(parse_place, payload)
    raise NotFoundError(f"The wiki has no page called '{title}'") from missing


def _names_for(title: str) -> list[str]:
    """What the page may be called, if not that. "Mining Guild (60 Mining)" and "Dwarven Mine,
    Falador" say more than its name, but "Cook (Lumbridge)" is the name."""
    without_note = re.sub(r"\s*\([^()]*\)$", "", title)
    names = [title, without_note, without_note.partition(",")[0].strip()]
    return [name for name in dict.fromkeys(names) if name]


def parse_place(payload: dict[str, Any]) -> WikiPlace:
    """The answer to ``action=parse``."""
    try:
        parsed = payload["parse"]
        page, source = parsed["title"], parsed["text"]
        if not isinstance(page, str) or not isinstance(source, str):
            raise TypeError("title or text")
        page_id, revid = parsed.get("pageid"), parsed.get("revid")
        place = WikiPlace(
            title=plain_text(parsed.get("displaytitle") or "") or page,
            page=page,
            page_id=page_id or None,
            revid=revid or None,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise UpstreamError("The wiki sent a page that can't be read") from exc
    if len(source) > MAX_ARTICLE_CHARS:
        raise UpstreamError(f"'{page}' is too long to read here")
    root = parse_html(source)
    if root is None:
        return place
    clear(root)
    if _find(root, "table", "disambig"):
        choices = _choices(root.iterfind(".//li"))
        return place.model_copy(update={"kind": "disambiguation", "choices": choices})
    if (notice := _removed_notice(root)) is not None:
        links = _choices(notice.iterfind(".//a[@href]"))
        gone = {"kind": "not_found", "summary": clip(_text(notice), MAX_SUMMARY_CHARS)}
        return place.model_copy(update={**gone, "choices": links})
    return place.model_copy(update=_describe(root, place, parsed.get("jsconfigvars")))


def _describe(root: etree._Element, place: WikiPlace, config: Any) -> dict[str, Any]:
    live = config.get("wgKartographerLiveData") if isinstance(config, dict) else None
    # Quests have their start marked, and maps further down of wherever else they lead.
    start = next(iter(root.xpath('.//*[@data-attr-param="startDisp"]')), None)
    if start is not None:
        labelled = [(_link_label(link) or "Start point", link) for link in _maps_in(start)]
        location = _start_text(start)
    else:
        labelled = _labelled_maps(root, place.title)
        location = _location(root)
    spots = _spots(labelled, live if isinstance(live, dict) else {}, place.title)
    choices = [] if spots or start is None else _choices(start.iterfind(".//a[@href]"))
    return {
        **_picture(root, place.title),
        "summary": _summary(root),
        "location_text": location,
        "map_version": _map_version(root),
        "spots": spots,
        "choices": choices,
    }


# ---------------------------------------------------------------------------- finding things


def _find(within: etree._Element, tag: str, name: str) -> list[etree._Element]:
    """Those with this class. Not with ``cssselect``, which is another dependency."""
    has_class = 'contains(concat(" ", normalize-space(@class), " "), $name)'
    return within.xpath(f".//{tag}[{has_class}]", name=f" {name} ")


def _above(node: etree._Element, name: str) -> etree._Element | None:
    """The nearest one around it with this class."""
    return next((n for n in node.iterancestors() if name in _classes(n)), None)


def _classes(node: etree._Element) -> list[str]:
    return (node.get("class") or "").split()


def clear(root: etree._Element) -> None:
    """Takes out what isn't for reading: footnotes, styles, and links to all that is related."""
    for tag, name in (("sup", "reference"), ("*", "navbox"), ("*", "infobox-bottom-links")):
        for node in _find(root, tag, name):
            _drop(node)
    for node in list(root.iter("style", "script")):
        _drop(node)


def _drop(node: etree._Element) -> None:
    """Without what follows it, which lxml has as a part of it."""
    if (parent := node.getparent()) is None:
        return
    before = node.getprevious()
    if before is None:
        parent.text = (parent.text or "") + (node.tail or "")
    else:
        before.tail = (before.tail or "") + (node.tail or "")
    parent.remove(node)


def _text(node: etree._Element) -> str:
    """As it reads in one line, with a comma where it goes on to the next."""
    parts: list[str] = []
    for event, child in etree.iterwalk(node, events=("start", "end")):
        is_break = child.tag == "br" if event == "start" else child.tag == "li"
        if event == "start":
            parts.append(child.text or "")
        if is_break:
            parts.append(", ")
        if event == "end" and child is not node:
            parts.append(child.tail or "")
    line = re.sub(r"\s+([,.;:])", r"\1", " ".join("".join(parts).split()))
    return re.sub(r"([,.;:])(?:,)+", r"\1", line).strip(" ,")


# ---------------------------------------------------------------------------- what it says


def _summary(root: etree._Element) -> str:
    body = next(iter(_find(root, "div", "mw-parser-output")), root)
    if text := next(_paragraphs(body), ""):
        end = _SENTENCE_END.search(text)
        return clip(text[: end.end()] if end else text, MAX_SUMMARY_CHARS)
    return ""


def _paragraphs(body: etree._Element) -> Iterator[str]:
    for paragraph in body.iterchildren("p"):
        if _WORD.search(text := _text(paragraph)):
            yield text


def _location(root: etree._Element) -> str:
    for box in _find(root, "table", "rsw-infobox"):
        cells = box.xpath('.//td[@data-attr-param="location"]') or [
            cell
            for heading in box.iter("th")
            if re.fullmatch(r"(scenery )?locations?", _text(heading), re.IGNORECASE)
            and (cell := heading.getnext()) is not None
        ]
        for cell in cells:
            text = _text(cell)
            if _WORD.search(text) and not _SAYS_NOTHING.fullmatch(text):
                return clip(text, _MAX_LOCATION_CHARS)
    return ""


def _start_text(cell: etree._Element) -> str:
    text = _text(cell)
    for link in _maps_in(cell):
        text = text.replace(_text(link), "", 1)
    # What is left of "(via one place → another)" when both were links to a map.
    return clip(re.sub(r"\s*\((via)?[\s→,]*\)", "", text).strip(" ."), _MAX_LOCATION_CHARS)


def _picture(root: etree._Element, title: str) -> dict[str, Any]:
    for box in _find(root, "table", "rsw-infobox"):
        # Newer infoboxes say which cell it is in. Older ones only have it look like one.
        cells = box.xpath('.//*[@data-attr-param="image"]') or _find(box, "td", "infobox-image")
        for picture in (picture for cell in cells for picture in cell.iter("img")):
            if (src := image_url(picture.get("src"))) and _is_picture(src):
                return {
                    "image_url": src,
                    "image_large_url": _larger(src, picture.get("data-file-width")),
                    "image_alt": clip(picture.get("alt") or title, _MAX_LABEL_CHARS),
                }
    return {}


def _is_picture(src: str) -> bool:
    """One of the pictures that the wiki itself has, and at the address that it seems to be."""
    url = urlsplit(src)
    parts = re.split(r"[/\\]", unquote(url.path))
    is_plain = len(parts) > 2 and not any(part in {"", ".", ".."} for part in parts[1:])
    return url.netloc == WIKI_HOST and parts[:2] == ["", "images"] and is_plain


def _larger(src: str, file_width: str | None) -> str:
    """The original can be ten times too large to look at, and take that much longer to come."""
    url = urlsplit(src)
    found = re.fullmatch(r"/images/thumb/([^/]+)/\d+px-([^/]+)", url.path)
    if not found:
        return src
    name, thumbnail = found.groups()
    is_huge = _NUMBER.fullmatch(file_width or "") and int(float(file_width or 0)) > _LARGE_PX
    path = f"thumb/{name}/{_LARGE_PX}px-{thumbnail}" if is_huge else name
    return urlunsplit(url._replace(path=f"/images/{path}"))


def _removed_notice(root: etree._Element) -> etree._Element | None:
    """What a page says of having been taken out of the game, if it does."""
    for box in _find(root, "table", "obsolete"):
        # Further down it is only about that section.
        if box.xpath("preceding::h2") or "historical purposes" not in _text(box):
            continue
        said = box.find(".//strong")
        return box if said is None else said
    return None


def _choices(nodes: Iterable[etree._Element]) -> list[PlaceChoice]:
    """The pages that these lead to, each a link or an entry of a list that begins with one."""
    found: dict[str, PlaceChoice] = {}
    for node in nodes:
        link = node if node.tag == "a" else node.find(".//a[@href]")
        page = linked_page(link.get("href")) if link is not None else None
        if page is None or "new" in _classes(link) or _NOT_ARTICLES.match(page):
            continue
        name, text = _text(link), "" if node is link else _text(_without_lists(node))
        description = text.removeprefix(name).lstrip(" ,:–-")
        if name:
            choice = PlaceChoice(title=name, page=page, description=clip(description, 120))
            found.setdefault(page, choice)
        if len(found) == MAX_CHOICES:
            break
    return list(found.values())


def _without_lists(node: etree._Element) -> etree._Element:
    copy = deepcopy(node)
    for nested in copy.xpath("./ul | ./ol | ./dl"):
        _drop(nested)
    return copy


# ---------------------------------------------------------------------------- the maps


def _maps_in(node: etree._Element) -> list[etree._Element]:
    kinds = {"mw-kartographer-map", "mw-kartographer-maplink"}
    return [n for n in node.iter("a", "div", "span") if not kinds.isdisjoint(_classes(n))]


class ArticleMaps:
    """Collect only visible frames, in document order, without merging adjacent maps."""

    def __init__(self, title: str, config: Any):
        self.title = _label(title)
        live = config.get("wgKartographerLiveData") if isinstance(config, dict) else None
        self.live = live if isinstance(live, dict) else {}
        self.spots: list[Spot] = []
        self.version: str | None = None

    def slot(self, frame: etree._Element) -> int | None:
        if len(self.spots) >= MAX_SPOTS:
            return None
        # A single anchor often carries both classes. Other frames wrap the map.
        for node in _maps_in(frame):
            if spot := _spot(_caption(node) or self.title, node, self.live):
                self.spots.append(spot)
                if version := _map_version(frame):
                    self.version = max(self.version or "", version)
                return len(self.spots) - 1
        return None


def _map_version(root: etree._Element) -> str | None:
    """That of the tiles that maps are drawn with here. Some ask for those of long ago."""
    current = [
        m
        for m in root.iter()
        if "mw-kartographer-map" in _classes(m) and not m.get("data-mapversion")
    ]
    versions = (_VERSION.search(node.get("style") or "") for node in current)
    return max((found[1] for found in versions if found), default=None)


def _labelled_maps(root: etree._Element, title: str) -> list[tuple[str, etree._Element]]:
    """Every map on the page, with what sets it apart from the others."""
    labelled, close_ups = [], []
    has_versions = bool(_find(root, "*", "infobox-switch-resources"))
    for node in _maps_in(root):
        versions = _above(node, "infobox-switch-resources")
        infobox = _above(node, "rsw-infobox")
        if versions is not None:
            label = _version_label(root, versions, node)
        elif infobox is not None and has_versions and "infobox-switch" in _classes(infobox):
            continue  # one of those above, which is the one on view
        elif _above(node, "advanced-map") is not None:
            close_ups.append((title, node))
            continue
        else:
            label = _caption(node) or ("" if infobox is not None else _row_label(node))
            label = label or _link_label(node) or _heading(node)
        labelled.append((label or title, node))
    # Large maps of a whole dungeon or mine. In a mine on its own map, the wiki has the uncut grid
    # there, which can't be compared, but also has each kind of rock marked on the mine's own.
    is_covered = any(surface_square(at) is None for _, n in labelled if (at := _centre(n)))
    for label, node in close_ups:
        at = _centre(node)
        if at and (not is_covered or surface_square(at)):
            labelled.append((label, node))
    return labelled


def _version_label(root: etree._Element, versions: etree._Element, node: etree._Element) -> str:
    """What the button that shows it in the infobox is called."""
    part = next((n for n in node.iterancestors() if n.get("data-attr-index")), None)
    index = None if part is None else part.get("data-attr-index")
    names = [f".{name}" for name in _classes(versions)]
    for box in _find(root, "table", "infobox-switch"):
        if box.get("data-resource-class") in names:
            for button in box.xpath(".//*[@data-switch-index=$index]", index=index):
                return _label(_text(button))
    return ""


def _caption(node: etree._Element) -> str:
    frame = _above(node, "thumbinner")
    captions = _find(frame, "*", "thumbcaption") if frame is not None else []
    text = _text(captions[0]) if captions else ""
    return "" if "spawns" in text else _label(text)


def _row_label(node: etree._Element) -> str:
    """The first thing in its row of a table that is a name and not a number."""
    row = next(node.iterancestors("tr"), None)
    for cell in [] if row is None else row.iterchildren("td", "th"):
        text = _text(cell)
        if _WORD.search(text) and not _MAP_LINK_TEXT.fullmatch(text):
            return _label(text)
    return ""


def _link_label(node: etree._Element) -> str:
    text = _text(node)
    return "" if _MAP_LINK_TEXT.fullmatch(text) or not _WORD.search(text) else _label(text)


def _heading(node: etree._Element) -> str:
    """Of the section, for a link in the middle of a text."""
    if "mw-kartographer-maplink" not in _classes(node):
        return ""
    headings = node.xpath("preceding::*[self::h2 or self::h3 or self::h4][1]")
    return _label(_text(headings[0])) if headings else ""


def _label(text: str) -> str:
    text = clip(text.rstrip(". "), _MAX_LABEL_CHARS)
    return text[:1].upper() + text[1:]


def _spots(
    labelled: list[tuple[str, etree._Element]], live: dict[str, Any], title: str
) -> list[Spot]:
    spots: list[Spot] = []
    for label, node in labelled:
        spot = _spot(label, node, live)
        if spot is None:
            continue
        same = next((i for i, other in enumerate(spots) if _is_same(other, spot)), None)
        if same is None:
            spots.append(spot)
            continue
        known = spots[same]
        changes: dict[str, Any] = {}
        if known.label != spot.label:
            changes["label"] = title  # neither name is right for both
        if not known.points and not known.polygons and known.map_id == spot.map_id:
            changes |= {"points": spot.points, "polygons": spot.polygons}
        spots[same] = known.model_copy(update=changes)
    spots.sort(key=_map_order)  # which keeps those on equal maps as they were
    seen: Counter[tuple[str, int]] = Counter()
    for spot in spots[:MAX_SPOTS]:
        seen[name := (spot.label, spot.map_id)] += 1
        if seen[name] > 1:
            spot.label += f" ({seen[name]})"
    return spots[:MAX_SPOTS]


def _map_order(spot: Spot) -> int:
    """Where one can walk to comes before other realms and copies of the world."""
    return {SURFACE: 0, PRIFDDINAS: 1, WORLD: 1}.get(spot.map_id, 2)


def _is_same(one: Spot, other: Spot) -> bool:
    here, there = (surface_square(spot.coords) or spot.coords for spot in (one, other))
    return (
        here.map_id == there.map_id
        and abs(here.x - there.x) <= _SAME_SPOT
        and abs(here.y - there.y) <= _SAME_SPOT
        # Floors of a building are different places, if the page tells them apart.
        and (here.plane == there.plane or one.label == other.label)
    )


def _spot(label: str, node: etree._Element, live: dict[str, Any]) -> Spot | None:
    at = _centre(node)
    if at is None:
        return None
    zoom = _number(node.get("data-zoom"), 2)
    scale = 2.0 ** max(-4, min(6, zoom))
    # What is marked outside of the frame belongs to other maps on the page.
    width, height = (_number(node.get(f"data-{s}"), _DEFAULT_FRAME_PX) for s in ("width", "height"))
    reach = max(width, height, 100) / 2 / scale + _SAME_SPOT
    points, polygons = _marked(node, live, at, reach)
    x, y = _pin(at, points, polygons)
    return Spot(
        label=label,
        x=x,
        y=y,
        plane=at.plane,
        map_id=at.map_id,
        zoom=int(max(-2, min(3, zoom))),
        points=points,
        polygons=polygons,
    )


def _centre(node: etree._Element) -> Coords | None:
    x, y = (_number(node.get(f"data-{name}"), None) for name in ("lon", "lat"))
    plane = _number(node.get("data-plane"), 0)
    map_id = _number(node.get("data-mapid"), SURFACE)
    if x is None or y is None or not _is_square(x, y) or plane not in {0, 1, 2, 3}:
        return None
    if not WORLD <= map_id <= MAX_MAP_ID:
        return None
    return Coords(x=x, y=y, plane=int(plane), map_id=int(map_id))


def _number(text: str | None, default: Any) -> Any:
    return float(text) if text and _NUMBER.fullmatch(text.strip()) else default


def _is_square(x: Any, y: Any) -> bool:
    return all(
        isinstance(v, int | float) and math.isfinite(v) and 0 <= v <= _MAX_COORD for v in (x, y)
    )


def _marked(
    node: etree._Element, live: dict[str, Any], at: Coords, reach: float
) -> tuple[list[tuple[float, float]], list[list[tuple[float, float]]]]:
    points: list[tuple[float, float]] = []
    polygons: list[list[tuple[float, float]]] = []
    for kind, shape in _shapes(node, live, at.map_id):
        if kind == "Point":
            if (point := _point(shape)) and math.dist(point, (at.x, at.y)) <= reach * math.sqrt(2):
                points.append(point)
        elif (ring := _ring(shape)) and _reaches(ring, at, reach):
            polygons.append(ring)
    unique = [list(ring) for ring in dict.fromkeys(map(tuple, polygons))]
    return list(dict.fromkeys(points))[:MAX_POINTS], unique[:MAX_POLYGONS]


def _shapes(node: etree._Element, live: dict[str, Any], map_id: int) -> Iterator[tuple[str, Any]]:
    """The points and the outlines that this map asks for by the name of their group."""
    try:
        groups = json.loads(node.get("data-overlays") or "[]")
    except (ValueError, RecursionError):
        return
    for group in groups[:64] if isinstance(groups, list) else []:
        waiting = [live.get(group)] if isinstance(group, str) else []
        while waiting:
            item = waiting.pop(0)
            if isinstance(item, list):
                waiting += item
            if not isinstance(item, dict):
                continue
            if isinstance(features := item.get("features"), list):
                waiting += features
            shape, details = item.get("geometry"), item.get("properties")
            if not isinstance(shape, dict):
                continue
            drawn_on = details.get("mapID") if isinstance(details, dict) else None
            if drawn_on is not None and str(drawn_on) != str(map_id):
                continue
            yield from _parts(shape.get("type"), shape.get("coordinates"))


def _parts(kind: Any, coordinates: Any) -> Iterator[tuple[str, Any]]:
    if not isinstance(coordinates, list):
        return
    if kind == "Point":
        yield "Point", coordinates
    elif kind == "MultiPoint":
        yield from (("Point", point) for point in coordinates)
    elif kind == "Polygon":
        yield from (("Ring", ring) for ring in coordinates)
    elif kind == "MultiPolygon":
        for polygon in coordinates:
            yield from _parts("Polygon", polygon)


def _point(raw: Any) -> tuple[float, float] | None:
    if not isinstance(raw, list) or len(raw) < 2 or not _is_square(raw[0], raw[1]):
        return None
    return round(float(raw[0]), 1), round(float(raw[1]), 1)


def _ring(raw: Any) -> list[tuple[float, float]] | None:
    points = [_point(point) for point in raw] if isinstance(raw, list) else []
    ring = [point for point in points if point]
    if len(ring) != len(points):
        return None
    if ring and ring[0] == ring[-1]:
        ring.pop()  # which only says that it is closed
    if len(ring) < 3 or any(max(v) - min(v) >= _WORLD_WIDE for v in zip(*ring, strict=True)):
        return None
    step = math.ceil(len(ring) / MAX_VERTICES)
    return ring[::step]


def _reaches(ring: list[tuple[float, float]], at: Coords, reach: float) -> bool:
    west, south, east, north = _box(ring)
    return west - reach <= at.x <= east + reach and south - reach <= at.y <= north + reach


def _box(points: list[tuple[float, float]]) -> tuple[float, float, float, float]:
    xs, ys = zip(*points, strict=True)
    return min(xs), min(ys), max(xs), max(ys)


def _pin(
    at: Coords, points: list[tuple[float, float]], polygons: list[list[tuple[float, float]]]
) -> tuple[float, float]:
    """The middle of the map, unless what it is about is somewhere else on it."""
    marks = [*points, *(corner for ring in polygons for corner in ring)]
    if not marks:
        return at.x, at.y
    west, south, east, north = _box(marks)
    if west - 1 <= at.x <= east + 1 and south - 1 <= at.y <= north + 1:
        return at.x, at.y
    middles = [((w + e) / 2, (s + n) / 2) for w, s, e, n in map(_box, polygons)]
    return min([*middles, *points], key=lambda middle: math.dist(middle, (at.x, at.y)))
