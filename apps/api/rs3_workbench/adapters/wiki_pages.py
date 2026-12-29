"""Wiki pages: quest quick guides parsed into steps, extracts, and articles to read."""

import asyncio
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Any, TypeGuard
from urllib.parse import quote

from pydantic import BaseModel, Field

from rs3_workbench.adapters import wikitext
from rs3_workbench.adapters.wiki_bucket import chunked
from rs3_workbench.adapters.wiki_html import (
    MAX_ARTICLE_CHARS,
    NO_SUCH_PAGE,
    clip,
    plain_text,
    sanitise,
    wiki_url,
)
from rs3_workbench.adapters.wiki_http import PoliteClient
from rs3_workbench.adapters.wiki_places import ArticleMaps, Spot
from rs3_workbench.core.steps import DialogueChoice, ItemNeed, StepDraft
from rs3_workbench.errors import NotFoundError, UpstreamError

# Bump when parsing changes enough that cached guides should be rebuilt.
PARSER_VERSION = 2
QUICK_GUIDE_SUFFIX = "/Quick guide"
MAX_TITLES_PER_REQUEST = 50
MAX_EXTRACT_CHARS = 8000
MAX_SEARCH_HITS = 6
MAX_SNIPPET_CHARS = 240

_LEADING_QUANTITY = re.compile(r"^\s*(\d[\d,]*)\s*(?:x\s+)?(?=\D)")
_LIST_ITEM = re.compile(r"^([*#:]+)\s*(.*)$", re.DOTALL)
_CHOICE = re.compile(r"^(\d)\s+(.+)$", re.DOTALL)
_DIALOGUE_TEMPLATES = frozenset({"chat options", "chat option"})
_BOILERPLATE_SECTIONS = frozenset({"", "overview", "rewards", "required for completing"})
# Those that a guide without steps of its own names other guides with.
_GUIDE_TEMPLATES = frozenset({"main", "questicon"})
_NOT_IN_TITLES = re.compile(r"[\x00-\x1f\x7f<>\[\]{}|]")


class SkillNeed(BaseModel):
    skill: str
    level: int
    ironman_only: bool = False


class QuestRequirements(BaseModel):
    start: str = ""
    difficulty: str = ""
    length: str = ""
    is_members: bool | None = None
    skills: list[SkillNeed] = Field(default_factory=list)
    # Non-skill prerequisites, verbatim: the wiki words these too freely to evaluate.
    other: list[str] = Field(default_factory=list)
    items: list[ItemNeed] = Field(default_factory=list)
    recommended: list[str] = Field(default_factory=list)
    kills: list[str] = Field(default_factory=list)


class GuideSection(BaseModel):
    title: str
    items: list[ItemNeed] = Field(default_factory=list)
    recommended: list[ItemNeed] = Field(default_factory=list)


class SubquestLink(BaseModel):
    """A part of a quest that has a guide, and so a run, of its own."""

    title: str
    page: str
    url: str


class QuickGuide(BaseModel):
    quest_page: str
    guide_title: str
    # Where the wiki's page about the quest is. Someone else's if it isn't ``quest_page``.
    overview_page: str | None = None
    source_page_id: int | None = None
    source_revid: int | None = None
    quest_revid: int | None = None
    content_hash: str
    parser_version: int = PARSER_VERSION
    requirements: QuestRequirements
    sections: list[GuideSection]
    steps: list[StepDraft]
    # In the order they are done in. Only looked for when there are no steps.
    subquests: list[SubquestLink] = Field(default_factory=list)

    @property
    def is_usable(self) -> bool:
        """False when the page has a layout the parser found no steps in."""
        return any(step.title.strip() for step in self.steps)

    @property
    def is_hub(self) -> bool:
        """Whether all it does is lead to the guides of its subquests."""
        return not self.is_usable and bool(self.subquests)

    @property
    def titles(self) -> set[str]:
        """Every name that the wiki has it under. They differ where one page is a redirect."""
        names = {self.quest_page, self.guide_title.removesuffix(QUICK_GUIDE_SUFFIX)}
        return names | ({self.overview_page} if self.overview_page else set())


@dataclass(frozen=True)
class PageSource:
    title: str
    page_id: int
    revid: int
    text: str


class WikiPage(BaseModel):
    page_name: str
    page_id: int
    revid: int
    content_hash: str
    extract_text: str
    sections: list[str]
    source_url: str


class WikiSection(BaseModel):
    index: str
    level: int
    line: str
    # With "wiki-sec-" before it, the id of the heading in ``WikiArticle.html``.
    anchor: str


class SearchHit(BaseModel):
    title: str
    # The words around what was found, as plain text. Can be empty.
    snippet: str


@dataclass(frozen=True)
class RenderedPage:
    """An article as the wiki shows it, already sanitised."""

    title: str
    page: str
    page_id: int | None
    revid: int | None
    sections: list[WikiSection]
    html: str
    maps: list[Spot] = field(default_factory=list)
    map_version: str | None = None


# --------------------------------------------------------------------------- parsing


def parse_quick_guide(
    overview: PageSource | None, guide: PageSource, quest: str | None = None
) -> QuickGuide:
    """``quest`` is the title that both were asked for by, which can have led to other quests."""
    sections: list[GuideSection] = []
    steps: list[StepDraft] = []
    parent = ""
    for section in wikitext.split_sections(wikitext.strip_comments(guide.text)):
        if section.level == 2:
            parent = section.title
        title = section.title
        if section.level > 2 and parent and parent.casefold() not in _BOILERPLATE_SECTIONS:
            title = f"{parent} – {section.title}"
        if title.casefold() in _BOILERPLATE_SECTIONS:
            continue

        entry = GuideSection(title=title)
        section_steps: list[StepDraft] = []
        body = wikitext.expand_galleries(section.body)
        end_of_list = None
        for start, end, template in wikitext.iter_templates(body):
            if end_of_list is not None:
                _following_images(section_steps[-1], body[end_of_list:start])
                end_of_list = None
            if template.key == "needed":
                entry.items += parse_item_list(", ".join(template.positional))
                entry.recommended += parse_item_list(template.named.get("recommended", ""))
            elif template.key == "checklist" and (
                parsed_steps := _parse_checklist(template.raw_body, title)
            ):
                section_steps += parsed_steps
                end_of_list = end
        if end_of_list is not None:
            _following_images(section_steps[-1], body[end_of_list:])
        if section_steps or entry.items:
            sections.append(entry)
            steps += section_steps

    quest_page = guide.title.removesuffix(QUICK_GUIDE_SUFFIX)
    about = overview
    if overview and (quest is None or _is_same_title(overview.title, quest)):
        quest_page = overview.title
    elif overview and overview.title != quest_page:
        # The title of a subquest may lead to the quest it is part of. That one has a guide, a
        # name and requirements of its own, none of which are this one's.
        about = None
    digest = sha256(guide.text.encode())
    if about:
        digest.update(b"\x00" + about.text.encode())
    parsed = QuickGuide(
        quest_page=quest_page,
        guide_title=guide.title,
        overview_page=overview.title if overview else None,
        source_page_id=guide.page_id,
        source_revid=guide.revid,
        quest_revid=about.revid if about else None,
        content_hash=digest.hexdigest(),
        requirements=parse_quest_details(about.text) if about else QuestRequirements(),
        sections=sections,
        steps=steps,
    )
    if not parsed.is_usable:
        parsed.subquests = parse_subquests(quest_page, guide)
    return parsed


def _is_same_title(one: str, other: str) -> bool:
    return wikitext.page_title(one).casefold() == wikitext.page_title(other).casefold()


def parse_subquests(quest_page: str, guide: PageSource) -> list[SubquestLink]:
    """The quests whose quick guides this one leads to, in order.

    The wiki has several ways to do so: a link, an icon with one, "Main article:" above a section,
    and showing the whole guide as part of this one.
    """
    own = {quest_page.casefold(), guide.title.removesuffix(QUICK_GUIDE_SUFFIX).casefold()}
    pages: dict[str, str] = {}
    for section in wikitext.split_sections(wikitext.strip_comments(guide.text)):
        if section.title.casefold() in _BOILERPLATE_SECTIONS:
            continue
        for target in wikitext.targets(section.body, _GUIDE_TEMPLATES):
            title = wikitext.page_title(target)
            page = title.removesuffix(QUICK_GUIDE_SUFFIX).strip()
            if page and page != title and not _NOT_IN_TITLES.search(page):
                pages.setdefault(page.casefold(), page)
    found = [page for key, page in pages.items() if key not in own]
    # They are named after the quest they belong to. Any others are only mentioned, if so.
    prefix = f"{quest_page}: ".casefold()
    parts = [page for page in found if page.casefold().startswith(prefix)]
    return [
        SubquestLink(title=page[len(prefix) :] if parts else page, page=page, url=wiki_url(page))
        for page in parts or found
    ]


def _attach_images(step: StepDraft, images: list[tuple[str, str]]) -> None:
    for file, caption in images:
        saved = step.detail.setdefault("images", [])
        if len(saved) >= 12:
            break
        if any(image["file"] == file for image in saved):
            continue
        url = "https://runescape.wiki/w/Special:FilePath/" + quote(file, safe="")
        saved.append(
            {"file": file, "url": url, "thumb_url": url + "?width=640", "caption": caption}
        )


def _following_images(step: StepDraft, body: str) -> None:
    """Pictures just after the closing braces also belong to the last instruction."""
    for line in wikitext.split_top_level(body, "\n"):
        rest, images = wikitext.take_images(line)
        if wikitext.plain_text(rest).strip("*#: "):
            break
        _attach_images(step, images)


def _parse_checklist(body: str, section: str) -> list[StepDraft]:
    steps: list[StepDraft] = []
    previous = None
    # Chat templates span lines, so only newlines outside templates separate steps.
    for line in wikitext.split_top_level(body, "\n"):
        rest, images = wikitext.take_images(line)
        match = _LIST_ITEM.match(rest.strip())
        content = match[2] if match else rest
        title = wikitext.plain_text(content)
        if not title:
            if previous:
                _attach_images(previous, images)
            continue
        if not match:
            previous = None
            continue
        markers = match[1]
        dialogue = _parse_dialogue(content)
        detail: dict[str, Any] = {}
        if len(markers) > 1:
            detail["indent"] = len(markers) - 1
        if markers.endswith(":"):
            detail["note"] = True
        if dialogue:
            detail["dialogue"] = [choice.model_dump(exclude_none=True) for choice in dialogue]
        if linked := wikitext.links(content):
            detail["links"] = [{"page": page, "label": label} for page, label in linked]
        previous = StepDraft(section=section, title=title, detail=detail)
        _attach_images(previous, images)
        steps.append(previous)
    return steps


def _parse_dialogue(content: str) -> list[DialogueChoice]:
    choices = []
    for _, _, template in wikitext.iter_templates(content):
        if template.key not in _DIALOGUE_TEMPLATES:
            continue
        for argument in template.positional:
            text = wikitext.plain_text(argument)
            if match := _CHOICE.match(text):
                choices.append(DialogueChoice(option=int(match[1]), text=match[2]))
            elif text:
                choices.append(DialogueChoice(text=text))
    return choices


def parse_item_list(source: str) -> list[ItemNeed]:
    parts = (part.strip() for part in wikitext.split_top_level(source, ","))
    return [need for part in parts if (need := parse_item(part))]


def parse_item(source: str) -> ItemNeed | None:
    text = wikitext.plain_text(source).rstrip(".")
    if not text:
        return None
    match = _LEADING_QUANTITY.match(text)
    quantity = int(match[1].replace(",", "")) if match else 1
    pages = [page for page, _ in wikitext.links(source)]
    if not pages:
        return ItemNeed(name=text, quantity=quantity, text=text, is_entity=False)
    return ItemNeed(name=pages[0], quantity=max(1, quantity), text=text, related=pages[1:])


def parse_quest_details(text: str) -> QuestRequirements:
    template = wikitext.find_template(wikitext.strip_comments(text), "Quest details")
    if template is None:
        return QuestRequirements()
    fields = template.named
    skills, other = _parse_requirement_lines(fields.get("requirements", ""), ironman_only=False)
    iron_skills, iron_other = _parse_requirement_lines(fields.get("ironman", ""), ironman_only=True)
    members = wikitext.plain_text(fields.get("members", "")).casefold()
    return QuestRequirements(
        start=wikitext.plain_text(fields.get("start", "")),
        difficulty=wikitext.plain_text(fields.get("difficulty", "")),
        length=wikitext.plain_text(fields.get("length", "")),
        is_members={"yes": True, "no": False}.get(members),
        skills=skills + iron_skills,
        other=other + [f"Ironman: {line}" for line in iron_other],
        items=[need for line in _bullets(fields.get("items", "")) if (need := parse_item(line))],
        recommended=[wikitext.plain_text(line) for line in _bullets(fields.get("recommended", ""))],
        kills=[wikitext.plain_text(line) for line in _bullets(fields.get("kills", ""))],
    )


def _bullets(source: str) -> list[str]:
    """Top-level bullets only; nested ones elaborate on their parent."""
    lines = wikitext.split_top_level(source, "\n")
    return [m[2] for line in lines if (m := _LIST_ITEM.match(line.strip())) and len(m[1]) == 1]


def _parse_requirement_lines(
    source: str, *, ironman_only: bool
) -> tuple[list[SkillNeed], list[str]]:
    skills, other = [], []
    for line in _bullets(source):
        need = wikitext.find_template(line, "Skillreq")
        remainder = wikitext.plain_text(line)
        if need and len(need.positional) >= 2 and need.positional[1].isdigit():
            skill, level = need.positional[0], int(need.positional[1])
            skills.append(SkillNeed(skill=skill, level=level, ironman_only=ironman_only))
            # "38 Cooking, or completion of X" has an alternative worth showing verbatim.
            if remainder == f"{level} {skill}":
                continue
        if remainder:
            other.append(remainder)
    return skills, other


def parse_rendered(payload: dict[str, Any]) -> RenderedPage:
    """The answer to ``action=parse``."""
    try:
        parsed = payload["parse"]
        page, source = parsed["title"], parsed["text"]
        if not isinstance(page, str) or not isinstance(source, str):
            raise TypeError("title or text")
        sections = [
            WikiSection(
                index=str(section["index"]),
                level=int(section["level"]),
                line=plain_text(section["line"]),
                anchor=section["anchor"],
            )
            for section in parsed["sections"]
        ]
        page_id, revid = parsed.get("pageid"), parsed.get("revid")
        title = plain_text(parsed.get("displaytitle") or "") or page
    except (KeyError, TypeError, ValueError) as exc:
        raise UpstreamError("The wiki sent a page that can't be read") from exc
    if len(source) > MAX_ARTICLE_CHARS:
        raise UpstreamError(f"'{page}' is too long to show here")
    # A page that isn't saved as such has 0 for either.
    maps = ArticleMaps(title, parsed.get("jsconfigvars"))
    html = sanitise(source, page, maps.slot)
    return RenderedPage(
        title, page, page_id or None, revid or None, sections, html, maps.spots, maps.version
    )


def parse_search(payload: dict[str, Any], limit: int = MAX_SEARCH_HITS) -> list[SearchHit]:
    """The answer to ``list=search``, the best first, and no more than were asked for."""
    try:
        return [
            SearchHit(title=hit["title"], snippet=_snippet(hit.get("snippet") or ""))
            for hit in payload["query"]["search"][:limit]
        ]
    except (KeyError, TypeError, ValueError) as exc:
        raise UpstreamError("The wiki sent search results that can't be read") from exc


def _snippet(source: str) -> str:
    """Without the markup around the words that were found."""
    text = re.sub(r"\(\s+", "(", re.sub(r"\s+([,.;:)])", r"\1", plain_text(source)))
    return clip(text, MAX_SNIPPET_CHARS)


# -------------------------------------------------------------------------- fetching


class WikiPages:
    def __init__(self, client: PoliteClient) -> None:
        self._client = client

    async def fetch_sources(
        self, titles: Iterable[str], *, batch: int = 10
    ) -> dict[str, PageSource | None]:
        """Current wikitext per requested title; ``None`` when the page does not exist."""
        pages = await self._query_revisions(titles, rvprop="ids|content", batch=batch)
        try:
            return {
                title: PageSource(
                    page["title"],
                    page["pageid"],
                    page["revisions"][0]["revid"],
                    page["revisions"][0]["slots"]["main"]["content"],
                )
                if page
                else None
                for title, page in pages.items()
            }
        except (KeyError, IndexError, TypeError) as exc:
            raise UpstreamError("The wiki sent a page without its text") from exc

    async def fetch_titles_using(self, template: str) -> list[str]:
        """Every article that this template is on."""
        titles: list[str] = []
        continuation: dict[str, Any] = {}
        seen: set[str] = set()
        while True:
            payload = await self._client.wiki(
                {
                    "action": "query",
                    "list": "embeddedin",
                    "eititle": f"Template:{template}",
                    "einamespace": 0,
                    "eilimit": 500,
                    **continuation,
                }
            )
            query = payload.get("query")
            pages = query.get("embeddedin") if isinstance(query, dict) else None
            if not isinstance(pages, list) or not all(
                isinstance(page, dict) and isinstance(page.get("title"), str) for page in pages
            ):
                raise UpstreamError(f"The wiki's list of pages with '{template}' is malformed")
            titles += [page["title"] for page in pages]
            following = payload.get("continue")
            if following is None:
                return list(dict.fromkeys(titles))
            token = following.get("eicontinue") if isinstance(following, dict) else None
            if not isinstance(token, str) or not token.strip():
                raise UpstreamError(f"The wiki's list of pages with '{template}' breaks off")
            if token in seen:  # any earlier one, or it could go around in circles forever
                raise UpstreamError(f"The wiki repeated a part of the pages with '{template}'")
            seen.add(token)
            continuation = following

    async def fetch_revids(self, titles: Iterable[str]) -> dict[str, int | None]:
        """Latest revision id per title, up to 50 titles per request."""
        pages = await self._query_revisions(
            titles, rvprop="ids|timestamp", batch=MAX_TITLES_PER_REQUEST
        )
        return {t: page["revisions"][0]["revid"] if page else None for t, page in pages.items()}

    async def fetch_titles(self, page_ids: Iterable[int]) -> dict[int, str | None]:
        """Where each page lives now. An id survives a move, with or without a redirect."""
        titles: dict[int, str | None] = {}
        for chunk in chunked(sorted(set(page_ids)), MAX_TITLES_PER_REQUEST):
            query = await self._query(
                {"prop": "info", "pageids": "|".join(str(page_id) for page_id in chunk)}
            )
            found = {page.get("pageid"): page for page in query["pages"]}
            for page_id in chunk:
                page = found.get(page_id)
                titles[page_id] = page["title"] if _exists(page, f"page {page_id}") else None
        return titles

    async def _query_revisions(
        self, titles: Iterable[str], *, rvprop: str, batch: int
    ) -> dict[str, dict[str, Any] | None]:
        """Each title's page with its latest revision, or None for one that doesn't exist."""
        found: dict[str, dict[str, Any] | None] = {}
        for chunk in chunked(sorted(set(titles)), batch):
            query = await self._query(
                {
                    "prop": "revisions",
                    "rvprop": rvprop,
                    "rvslots": "main",
                    "redirects": 1,
                    "titles": "|".join(chunk),
                }
            )
            renamed = {
                r["from"]: r["to"] for key in ("normalized", "redirects") for r in query[key]
            }
            # A page is listed again with each continuation, and only one has its revision.
            pages: dict[str, dict[str, Any]] = {}
            for page in filter(lambda page: "title" in page, query["pages"]):
                pages[page["title"]] = pages.get(page["title"], {}) | page
            for title in chunk:
                resolved = title
                for _ in range(3):  # normalisation, then at most a double redirect
                    resolved = renamed.get(resolved, resolved)
                page = pages.get(resolved)
                if not _exists(page, f"'{title}'"):
                    found[title] = None
                elif page.get("revisions"):
                    found[title] = page
                else:
                    raise UpstreamError(f"The wiki left out the revision of '{title}'")
        return found

    async def _query(self, params: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
        """``action=query`` followed to its end, with the lists of every part joined."""
        combined: dict[str, list[dict[str, Any]]] = {"pages": [], "normalized": [], "redirects": []}
        continuation: dict[str, Any] = {}
        while True:
            payload = await self._client.wiki({"action": "query", **params, **continuation})
            query = payload.get("query")
            if not isinstance(query, dict) or not isinstance(query.get("pages"), list):
                raise UpstreamError("The wiki's answer has no list of pages")
            for key, values in combined.items():
                values += query.get(key, [])
            following = payload.get("continue") or {}
            if not following:
                return combined
            if following == continuation:
                raise UpstreamError("The wiki repeated a page of results")
            continuation = following

    async def fetch_guide_sources(self, quest: str) -> tuple[PageSource | None, PageSource | None]:
        """The page about a quest and its quick guide, or whatever they redirect to."""
        guide_title = quest + QUICK_GUIDE_SUFFIX
        sources = await self.fetch_sources([quest, guide_title])
        return sources[quest], sources[guide_title]

    async def fetch_page(self, title: str) -> WikiPage:
        source = (await self.fetch_sources([title]))[title]
        if source is None:
            raise NotFoundError(f"The wiki has no page called '{title}'")
        return page_from_source(source)

    async def fetch_rendered(self, title: str) -> RenderedPage:
        """The page as the wiki shows it, following a redirect."""
        try:
            payload = await self._client.wiki(
                {
                    "action": "parse",
                    "page": title,
                    "prop": "text|displaytitle|sections|revid|jsconfigvars",
                    "disableeditsection": 1,
                    "redirects": 1,
                }
            )
        except UpstreamError as exc:
            if exc.details.get("wiki_code") in NO_SUCH_PAGE:
                raise NotFoundError(f"The wiki has no page called '{title}'") from exc
            raise
        return await asyncio.to_thread(parse_rendered, payload)

    async def search(self, query: str, limit: int = MAX_SEARCH_HITS) -> list[SearchHit]:
        """Articles with these words in them, wherever they are. One request."""
        payload = await self._client.wiki(
            {
                "action": "query",
                "list": "search",
                "srsearch": query,
                "srnamespace": 0,
                "srlimit": limit,
                "srprop": "snippet|titlesnippet",
            }
        )
        return parse_search(payload, limit)


def _exists(page: dict[str, Any] | None, what: str) -> TypeGuard[dict[str, Any]]:
    """Only an explicit "missing" means a page is gone. One the wiki didn't mention is a fault in
    the answer, and must not be taken for a deletion."""
    if page is None:
        raise UpstreamError(f"The wiki's answer left out {what}")
    if page.get("invalid"):
        raise NotFoundError(f"The wiki can't have a page called {what}")
    return page.get("missing") is not True


def page_from_source(source: PageSource) -> WikiPage:
    sections = wikitext.split_sections(wikitext.strip_comments(source.text))
    parts = [
        f"{section.title}\n{wikitext.plain_text(section.body)}".strip() for section in sections
    ]
    return WikiPage(
        page_name=source.title,
        page_id=source.page_id,
        revid=source.revid,
        content_hash=sha256(source.text.encode()).hexdigest(),
        extract_text="\n\n".join(part for part in parts if part)[:MAX_EXTRACT_CHARS],
        sections=[section.title for section in sections if section.title],
        source_url=wiki_url(source.title),
    )
