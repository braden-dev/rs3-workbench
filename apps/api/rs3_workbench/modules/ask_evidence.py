"""What the database already knows about a question, found without a model.

This is all of the answer when AI is off, and the starting point when it is on.
"""

import re

from rs3_workbench.core.acquisition import AcquisitionResolver
from rs3_workbench.core.entities import EntityRef, EntityResolver
from rs3_workbench.core.runs import RunEngine
from rs3_workbench.core.travel import TravelResolver
from rs3_workbench.llm.core_tools import open_run, run_card, travel_card
from rs3_workbench.llm.tool_registry import EvidenceCard, ToolContext
from rs3_workbench.modules.items.tools import ItemArgs, lookup_item
from rs3_workbench.modules.quests.module import NextQuestsArgs, QuestArgs, QuestsModule

MAX_NAME_WORDS = 6
MAX_MENTIONS = 3
# "What quest should I do next?", as long as it isn't about a particular one.
_WHICH_QUEST = re.compile(
    r"(?=.*\bquests?\b)"
    r".*\b(?:next|should i|recommend\w*|suggest\w*|optimal|ready|can i (?:do|start))\b",
    re.IGNORECASE | re.DOTALL,
)


class EvidenceFinder:
    def __init__(
        self,
        entities: EntityResolver,
        acquisition: AcquisitionResolver,
        travel: TravelResolver,
        runs: RunEngine,
        quests: QuestsModule,
    ) -> None:
        self._entities = entities
        self._acquisition = acquisition
        self._travel = travel
        self._runs = runs
        self._quests = quests

    def gather(self, ctx: ToolContext, question: str) -> list[EvidenceCard]:
        cards: list[EvidenceCard] = []
        mentions = self._mentions(question)
        for ref in mentions:
            if ref.kind in ("item", "material"):
                args = ItemArgs(item=ref.name)
                cards += lookup_item(ctx, args, self._entities, self._acquisition)
            elif ref.kind in ("quest", "guide"):
                cards += self._quests.lookup_quest(ctx, QuestArgs(quest=ref.page_name))
        if _WHICH_QUEST.match(question) and not any(r.kind in ("quest", "guide") for r in mentions):
            cards += self._quests.suggest_next(ctx, NextQuestsArgs())
        cards += self._places(ctx, "places you mentioned", question)
        if run := open_run(ctx, self._runs):
            step = next((s for s in run.steps if s.id == run.active_step_id), None)
            cards.append(run_card(run))
            if step:
                cards += self._places(ctx, "your current step", step.title)
        return cards

    def _places(self, ctx: ToolContext, label: str, text: str) -> list[EvidenceCard]:
        options = self._travel.for_text(text, ctx.account.account, limit=4)
        if not options:
            return []
        card = travel_card(options[0].matched_on, options)
        return [card.model_copy(update={"title": f"Travel for {label}"})]

    def _mentions(self, question: str) -> list[EntityRef]:
        """Names of known things in the question, longest first, without overlaps."""
        words = re.findall(r"[\w'’()+-]+", question)
        found: dict[str, EntityRef] = {}
        used: set[int] = set()
        for size in range(min(MAX_NAME_WORDS, len(words)), 0, -1):
            for start in range(len(words) - size + 1):
                span = range(start, start + size)
                name = " ".join(words[start : start + size])
                if used & set(span) or len(name) < 3:
                    continue
                match = self._entities.resolve(name, {"item", "material", "quest", "guide"})
                if match:
                    used |= set(span)
                    found.setdefault(match.ref.page_name, match.ref)
        return list(found.values())[:MAX_MENTIONS]
