"""What the database already knows about a question, found without a model.

This is all of the answer when AI is off, and the starting point when it is on.
"""

import re
from contextlib import suppress

from rs3_workbench.core.entities import EntityRef, EntityResolver
from rs3_workbench.core.runs import Run, RunEngine, RunStep
from rs3_workbench.core.skills import canonical_skill
from rs3_workbench.core.travel import TravelResolver
from rs3_workbench.db.knowledge import normalise_name
from rs3_workbench.errors import NotFoundError
from rs3_workbench.llm.core_tools import open_run, run_card, travel_card
from rs3_workbench.llm.tool_registry import EvidenceCard, ToolContext
from rs3_workbench.modules.items.module import ItemsModule
from rs3_workbench.modules.items.tools import ItemArgs
from rs3_workbench.modules.quests.module import NextQuestsArgs, QuestArgs, QuestsModule

MAX_NAME_WORDS = 6
MAX_MENTIONS = 3
# A name shorter than this is found in too many questions.
MIN_NAME_CHARS = 4
# "What quest should I do next?", as long as it isn't about a particular one.
_WHICH_QUEST = re.compile(
    r"(?=.*\bquests?\b)"
    r".*\b(?:next|should i|recommend\w*|suggest\w*|optimal|ready|can i (?:do|start))\b",
    re.IGNORECASE | re.DOTALL,
)
# What is asked about a run without saying which: "What's next?", "What do I bring?" Only as long as
# it doesn't go on about something else: "How do I continue training Farming?"
_END = r"(?:\s+(?:now|next|then|here|from here|please))*\s*(?:$|[?.!,;])"
_RUN = r"(?:quest(?!\s+(?:points?|cape|list|log))|step|run|guide|objective|detour)\b"
_THIS_RUN = rf"(?:(?:this|my|the)\s+)?(?:(?:current|active|open)\s+)?{_RUN}"
_OF_THIS = rf"(?:{_END}|\s+(?:in|of|for|on|with)\s+(?:{_THIS_RUN}|(?:this|it|that)\b{_END}))"
_TAKING = (
    r"(?:(?:need|have)(?:\s+to\s+(?:bring|get|take|have))?|bring|take)(?:\s+(?:with me|along))?"
)
_ABOUT_THE_RUN = re.compile(
    r"\b(?:"
    rf"(?:this|my|current|active)\s+(?:(?:current|active|open)\s+)?(?:{_RUN}|task\b{_END})"
    rf"|what(?:['’]?s| is| comes)?\s+next{_OF_THIS}|(?:now what|what now){_END}"
    rf"|what (?:should|do|must) i (?:(?:need|have) to )?do{_OF_THIS}|where (?:do|should) i go{_END}"
    rf"|(?:next|previous|last) (?:step|part|objective|task){_OF_THIS}|step \d+{_OF_THIS}"
    rf"|what (?:items? |gear |else )?(?:do|will|should|must) i {_TAKING}{_OF_THIS}"
    rf"|(?:i['’]?m|i am|am i|got|get) stuck{_OF_THIS}|stuck (?:here|on this)\b"
    rf"|(?:how (?:do|can|should) i|let['’]?s|can we|please) (?:continue|go on|carry on){_OF_THIS}"
    rf"|(?:continue|resume) (?:with )?{_THIS_RUN}|^\s*(?:continue|go on|carry on){_END}"
    r"|pin (?:this|that|it|(?:me )?an? (?:\w+ )?(?:note|reminder))\b|(?:my|the|a) pinned\b"
    r"|remind me (?:to|when|at|on)\b"
    r"|(?:tick|check|cross) (?:[\w'’]+ ){0,6}off\b|mark (?:[\w'’]+ ){0,6}(?:done|completed?)\b"
    r")",
    re.IGNORECASE,
)


class EvidenceFinder:
    def __init__(
        self,
        entities: EntityResolver,
        travel: TravelResolver,
        runs: RunEngine,
        items: ItemsModule,
        quests: QuestsModule,
    ) -> None:
        self._entities = entities
        self._travel = travel
        self._runs = runs
        self._items = items
        self._quests = quests

    def gather(
        self, ctx: ToolContext, question: str, *, may_look_up: bool = False
    ) -> list[EvidenceCard]:
        """``may_look_up`` is for whoever can still ask for the run, which is then only here if
        the question is about it."""
        cards: list[EvidenceCard] = []
        if ctx.quest_page:
            with suppress(NotFoundError):
                cards += self._quests.lookup_quest(ctx, QuestArgs(quest=ctx.quest_page))
        if re.search(
            r"\b(?:my quests|tracked (?:quests|guides|checklists)|quests (?:am i|i.m) tracking)\b",
            question,
            re.I,
        ):
            tracked = self._runs.list_runs(ctx.account)
            cards.append(
                EvidenceCard(
                    kind="run",
                    title="My quests",
                    facts=[
                        f"{run.title}: {run.steps_checked} of {run.steps_total} steps done"
                        for run in tracked[:30]
                    ]
                    or ["No tracked checklists"],
                )
            )
        mentions = self._mentions(question, note_open=ctx.note_id is not None)
        for ref in mentions:
            if ref.kind in ("item", "material"):
                cards += self._items.lookup_item(ctx, ItemArgs(item=ref.name))
            elif ref.kind in ("quest", "guide"):
                with suppress(NotFoundError):  # it was removed from the game
                    cards += self._quests.lookup_quest(ctx, QuestArgs(quest=ref.page_name))
        if _WHICH_QUEST.match(question) and not any(r.kind in ("quest", "guide") for r in mentions):
            cards += self._quests.suggest_next(ctx, NextQuestsArgs())
        cards += self._places(ctx, "places you mentioned", question)
        run = open_run(ctx, self._runs)
        if run and (not may_look_up or _is_about(run, question)):
            step = _active_step(run)
            cards.append(run_card(run))
            if step:
                cards += self._places(ctx, "your current step", step.title)
        return cards

    def open_run(self, ctx: ToolContext) -> str | None:
        """What the run is called that the player has open."""
        run = open_run(ctx, self._runs)
        return run.title if run else None

    def _places(self, ctx: ToolContext, label: str, text: str) -> list[EvidenceCard]:
        options = self._travel.for_text(text, ctx.account.account, limit=4)
        if not options:
            return []
        card = travel_card(options[0].matched_on, options)
        return [card.model_copy(update={"title": f"Travel for {label}"})]

    def _mentions(self, question: str, *, note_open: bool = False) -> list[EntityRef]:
        """Names of known things in the question, longest first, without overlaps."""
        # "Light" can itself be an item. A category isn't a request for that item.
        question = re.sub(r"\blight[ -]+sources?\b", " / ", question, flags=re.I)
        words = re.findall(r"[\w'’()+-]+", question)
        found: dict[str, EntityRef] = {}
        used: set[int] = set()
        for size in range(min(MAX_NAME_WORDS, len(words)), 0, -1):
            for start in range(len(words) - size + 1):
                span = range(start, start + size)
                name = " ".join(words[start : start + size])
                if used & set(span) or len(name) < 3:
                    continue
                # Longer names have priority. For the item "Note" alone, require an
                # acquisition phrase ("get a note") or a standalone item search.
                if name.casefold() in ("note", "notes"):
                    before = " ".join(words[max(0, start - 2) : start]).casefold()
                    obtaining = re.fullmatch(r"(?:get|find|obtain|buy|loot|receive) a", before)
                    if name.casefold() == "notes" or (
                        not obtaining and (note_open or len(words) > 1)
                    ):
                        continue
                match = self._entities.resolve(name, {"item", "material", "quest", "guide"})
                if not match and name.casefold() == "bank notes":
                    match = self._entities.resolve("Bank note", {"item"})
                if match:
                    used |= set(span)
                    found.setdefault(match.ref.page_name, match.ref)
        return list(found.values())[:MAX_MENTIONS]


def _active_step(run: Run) -> RunStep | None:
    return next((step for step in run.steps if step.id == run.active_step_id), None)


def _is_about(run: Run, question: str) -> bool:
    """Whether it asks how to go on, or names the run or somebody or something in its step."""
    if _ABOUT_THE_RUN.search(question):
        return True
    names = {run.title, run.target_entity or ""}
    if step := _active_step(run):
        for link in step.detail.get("links", []):
            names |= {link["page"], link["label"]}
    asked = f" {normalise_name(question)} "
    # A step may link to "Farming", but not everything about that is about the step.
    wanted = {
        normalise_name(name)
        for name in names
        if len(name) >= MIN_NAME_CHARS and canonical_skill(name) is None
    }
    return any(re.search(rf"\b{re.escape(name)}\b", asked) for name in wanted if name)
