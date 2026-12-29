"""What of a wiki page may reach the player's browser.

Anyone can edit the wiki, and the page this ends up in holds an access token. So nothing is
passed through: the source is parsed, and the result is written from scratch by ``sanitise``,
which knows a short list of tags and builds every attribute itself. What it doesn't know is
dropped, or replaced by its text.

The web client goes by the same lists again (``features/wiki/sanitise.ts``), for the sake of those
connected to a server that isn't this one.
"""

import re
from collections.abc import Callable
from html import escape
from urllib.parse import SplitResult, quote, unquote, urljoin, urlsplit, urlunsplit

import lxml.html
from lxml import etree

from rs3_workbench.errors import ValidationFailedError

# Bump whenever the output changes, above all when something is no longer let through: pages
# cleaned by an earlier version are then never served again.
SANITISER_VERSION = 2
MAX_ARTICLE_CHARS = 6_000_000
NO_SUCH_PAGE = frozenset({"missingtitle", "invalidtitle", "pagecannotexist"})

WIKI_HOST = "runescape.wiki"
_BASE = f"https://{WIKI_HOST}/"
_ARTICLE_PATH = "/w/"
# In front of every id, so that none can be mistaken for one of the app's own.
ID_PREFIX = "wiki-sec-"


def _names(text: str) -> frozenset[str]:
    return frozenset(text.split())


ALLOWED_TAGS = _names(
    """p div span h1 h2 h3 h4 h5 h6 ul ol li dl dt dd table thead tbody tfoot tr th td caption
    a img b strong i em u s small sup sub br hr blockquote pre code figure figcaption details
    summary abbr"""
)
_VOID_TAGS = frozenset({"br", "hr", "img"})
# Gone together with everything in them. Of any other unknown tag, the contents are kept.
_DROPPED_TAGS = _names(
    """script style iframe object embed form input textarea select button svg math noscript
    template link meta base head title frame frameset noframes noembed applet xmp plaintext
    audio video canvas map label"""
)
# The wiki's own furniture, and what only works or shows with its scripts and style sheets.
_DROPPED_CLASSES = _names(
    """navbox mw-editsection noprint toc magnify mw-empty-elt hidden advanced-data infobox-buttons
    infobox-switch-resources infobox-bottom-links GEChartBox"""
)
# Those that `apps/web/src/features/wiki/wiki.css` draws. Any others could be the app's own, and
# with them a page could pose as part of it.
_KEPT_CLASSES = _names(
    """wikitable rsw-infobox infobox-header infobox-subheader infobox-image infobox-padding
    infobox-full-width-content questdetails questdetails-header questdetails-info hatnote
    messagebox thumb tleft tright mw-halign-left mw-halign-right mw-halign-center gallery
    gallerybox gallerytext references reference coins inventory-image table-yes table-no table-na
    table-bg-green table-bg-red table-bg-yellow pullquote"""
)
_NUMBERS = {
    "td": ("colspan", "rowspan"),
    "th": ("colspan", "rowspan"),
    "img": ("width", "height"),
    "ol": ("start",),
    "li": ("value",),
}
_SCOPES = frozenset({"col", "row", "colgroup", "rowgroup"})

_HIDDEN = re.compile(r"display\s*:\s*none", re.IGNORECASE)
_NUMBER = re.compile(r"[0-9]{1,4}")
_HOST = re.compile(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?")
# Browsers drop some of these from a URL and read a backslash as a slash, which would make it
# lead elsewhere than it says here.
_UNSAFE_IN_URL = re.compile(r"[\x00-\x20\x7f-\x9f\\]")

_HAS_AUTHORITY = re.compile(r"(?:[a-z][a-z0-9+.-]*:)?//", re.IGNORECASE)
_OTHER_SCHEME = re.compile(
    r"(?:https?|ftp|javascript|vbscript|data|blob|about|mailto):", re.IGNORECASE
)
# What MediaWiki never has in a title, and characters that would only make it look like another.
_NOT_IN_TITLE = re.compile(
    r"[\x00-\x1f\x7f-\x9f<>\[\]|{}\\\ud800-\udfff\ufffd\u200b-\u200f\u2028-\u202e\u2060-\u2069]"
    r"|%[0-9a-fA-F]{2}"
)
_MAX_TITLE_BYTES = 255
# To show. What a page calls itself can be anything, unlike the name that it is saved under.
MAX_TITLE_CHARS = 200


# --------------------------------------------------------------------------- titles and URLs


def wiki_url(title: str, anchor: str = "") -> str:
    path = quote(title.replace(" ", "_"), safe="/:()',!")
    return f"{_BASE}w/{path}" + (f"#{quote(anchor, safe="/:()',!")}" if anchor else "")


def page_title(value: str) -> str:
    """The title of a page, given as such or as its address on the wiki. Raises for any other."""
    text = value.strip()
    if _HAS_AUTHORITY.match(text):
        url = _split_url(text)
        title = _page_of(url) if url and url.scheme == "https" and not url.query else None
        if title is None:
            raise ValidationFailedError("That is not the address of a RuneScape Wiki page")
        return title
    title = _clean_title(text)
    if title is None or _OTHER_SCHEME.match(text):
        raise ValidationFailedError("That can't be the title of a wiki page")
    return title


def _clean_title(text: str) -> str | None:
    """As MediaWiki writes it, without a section. None if no page can be called that."""
    if _NOT_IN_TITLE.search(text):
        return None
    title = " ".join(text.partition("#")[0].replace("_", " ").split()).lstrip(": ")
    parts = title.split("/")
    is_relative = parts[0] in {".", ".."} or any(part in {".", ".."} for part in parts[1:])
    if not title or is_relative or len(title.encode("utf-8", "replace")) > _MAX_TITLE_BYTES:
        return None
    return title[0].upper() + title[1:]


def linked_page(href: str | None) -> str | None:
    """The article that a link leads to, if that is where it leads."""
    url = _split_url(href)
    return _page_of(url) if url and not url.query else None


def image_url(src: str | None) -> str | None:
    """Only the wiki's own pictures: any other server would learn who is reading what."""
    url = _split_url(src)
    if url is None or url.scheme != "https":
        return None
    if url.netloc != WIKI_HOST and not url.netloc.endswith(f".{WIKI_HOST}"):
        return None
    return urlunsplit(url)


def _split_url(raw: str | None) -> SplitResult | None:
    """An address on the web that every browser reads the same way as this does, or None."""
    text = (raw or "").strip(" \t\r\n")
    if not text or _UNSAFE_IN_URL.search(text):
        return None
    try:
        url = urlsplit(urljoin(_BASE, text))
        host, port = url.hostname or "", url.port
    except ValueError:
        return None
    if url.scheme not in {"http", "https"} or not _HOST.fullmatch(host) or "@" in url.netloc:
        return None
    return url._replace(netloc=host if port is None else f"{host}:{port}")


def _page_of(url: SplitResult) -> str | None:
    """The article that this is the address of, if it is one."""
    if url.netloc != WIKI_HOST or not url.path.startswith(_ARTICLE_PATH):
        return None
    try:
        return _clean_title(unquote(url.path.removeprefix(_ARTICLE_PATH), errors="strict"))
    except UnicodeDecodeError:
        return None


# --------------------------------------------------------------------------- the sanitiser


def sanitise(
    source: str, page: str, map_slot: Callable[[etree._Element], int | None] | None = None
) -> str:
    """Safe HTML with the readable part of ``source``, the rendered text of ``page``."""
    root = parse_html(source)
    if root is None:
        return ""
    output: list[str] = []
    # What is still to be written, last first. No recursion, however deep the page nests.
    waiting: list[str | etree._Element] = [root]
    while waiting:
        node = waiting.pop()
        if isinstance(node, str):
            output.append(node)
            continue
        if _is_dropped(node):
            continue
        if "mw-kartographer-container" in (node.get("class") or "").split():
            # Never pass through the container, its attributes or its children.
            if map_slot and (index := map_slot(node)) is not None:
                output.append(f'<div class="wiki-map-slot" data-wiki-map="{index}"></div>')
            continue
        opening, closing = _tags(node, page)
        output += (opening, escape(node.text or ""))
        waiting.append(closing)
        for child in reversed(node):
            waiting += (escape(child.tail or ""), child)
    return "".join(output)


def plain_text(source: str) -> str:
    """For titles, headings and search results, which can have markup in them."""
    root = parse_html(source)
    if root is None:
        return ""
    etree.strip_elements(root, *_DROPPED_TAGS, with_tail=False)
    return " ".join("".join(root.itertext()).split())


def clip(text: str, length: int) -> str:
    """No longer than this, and not cut off within a word."""
    if len(text) <= length:
        return text
    return text[: length - 1].rsplit(" ", 1)[0].rstrip(" ,;:–-") + "…"


def parse_html(source: str) -> etree._Element | None:
    if not source.strip():
        return None
    parser = lxml.html.HTMLParser(encoding="utf-8", remove_comments=True, remove_pis=True)
    try:
        return lxml.html.document_fromstring(source.encode("utf-8", "replace"), parser)
    except etree.ParserError:  # nothing in it, such as only a comment
        return None


def _is_dropped(node: etree._Element) -> bool:
    if not isinstance(node.tag, str) or node.tag in _DROPPED_TAGS:
        return True
    # Hidden until one of the wiki's scripts shows it. Without its style it would be on view.
    if "hidden" in node.attrib or _HIDDEN.search(node.get("style") or ""):
        return True
    return not _DROPPED_CLASSES.isdisjoint((node.get("class") or "").split())


def _tags(node: etree._Element, page: str) -> tuple[str, str]:
    """What to write before and after the contents: nothing, for a tag that isn't allowed."""
    tag = node.tag
    if tag not in ALLOWED_TAGS:
        return "", ""
    attributes: dict[str, str] | None = {}
    if tag == "a":
        attributes = _link(node, page)
    elif tag == "img":
        attributes = _image(node)
    if attributes is None:
        return "", ""

    if identifier := node.get("id"):
        attributes["id"] = ID_PREFIX + identifier
    if title := node.get("title"):
        attributes["title"] = title
    if classes := [c for c in (node.get("class") or "").split() if c in _KEPT_CLASSES]:
        attributes["class"] = " ".join(classes)
    for name in _NUMBERS.get(tag, ()):
        if _NUMBER.fullmatch(value := node.get(name) or ""):
            attributes[name] = value
    if tag == "th" and (scope := node.get("scope")) in _SCOPES:
        attributes["scope"] = scope
    if tag == "details" and "open" in node.attrib:
        attributes["open"] = ""
    written = "".join(f' {name}="{escape(value)}"' for name, value in attributes.items())
    return f"<{tag}{written}>", "" if tag in _VOID_TAGS else f"</{tag}>"


def _link(node: etree._Element, page: str) -> dict[str, str] | None:
    """None for a link that leads nowhere useful, of which only the text is kept."""
    raw = (node.get("href") or "").strip()
    if raw.startswith("#"):  # to somewhere on this same page
        return _article_link(page, raw[1:])
    url = _split_url(raw)
    if url is None or "new" in (node.get("class") or "").split():  # there is no such page yet
        return None
    title = None if url.query else _page_of(url)
    if title is None:
        return {"href": urlunsplit(url), "target": "_blank", "rel": "noopener noreferrer"}
    if title.startswith("File:"):  # around nearly every picture, to a page about the picture
        return None
    return _article_link(title, url.fragment)


def _article_link(title: str, fragment: str) -> dict[str, str] | None:
    anchor = unquote(fragment)
    attributes = {
        "href": wiki_url(title, anchor),
        "rel": "noopener noreferrer",
        "data-wiki-page": title,
    }
    return attributes | ({"data-wiki-anchor": anchor} if anchor else {})


def _image(node: etree._Element) -> dict[str, str] | None:
    src = image_url(node.get("src"))
    if src is None:
        return None
    return {
        "src": src,
        "alt": node.get("alt") or "",
        "loading": "lazy",
        "referrerpolicy": "no-referrer",
    }
