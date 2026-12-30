"""What the model may look at, and what it may suggest.

Read-only *tools* gather evidence. *Proposals* describe a change the player can apply with one
click. Neither can change anything of the player's while the model is running. (A tool may add to
``knowledge.db``, which only caches the wiki.)
"""

import asyncio
import inspect
import json
import logging
import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationError

from rs3_workbench.adapters.wiki_http import counting_wiki_requests
from rs3_workbench.core.accounts import AccountContext
from rs3_workbench.errors import UpstreamError, WorkbenchError
from rs3_workbench.llm.schemas import ActionProposal, ProposalType, ToolCall, ToolResult, ToolSpec
from rs3_workbench.llm.ui_data import UiData

log = logging.getLogger(__name__)

EvidenceKind = Literal[
    "item",
    "travel",
    "quest",
    "run",
    "routine",
    "page",
    "search",
    "place",
    "wiki",
    "profile",
    "note",
]
PROPOSE_TOOL = "propose_action"
MAX_PROPOSALS = 4
MAX_WIKI_REQUESTS = 5
# Of those, to find out whether there is such an item at all. A failed attempt is one of them.
MAX_ITEM_CHECKS = 2
# To get the rest of an item, once those have shown that there is one: its recipes, shops,
# disassembly and drops.
MAX_ITEM_REQUESTS = 4
MAX_PROGRESS_CHARS = 60


class EnoughLookedUpError(UpstreamError):
    """An answer has had its share of the wiki. There is nothing wrong with the wiki itself."""

    def __init__(self) -> None:
        super().__init__("That is enough looking up for one answer")


class ToolArgs(BaseModel):
    """Base for tool arguments. Unknown fields are errors, so the model can't, say, pass an
    ``account_id``: whose data is read is decided by the request alone."""

    model_config = ConfigDict(extra="forbid")


@dataclass(frozen=True)
class PlanFacts:
    done: int
    total: int
    levels: frozenset[tuple[str, int]]
    xp: frozenset[tuple[str, int]]
    next_level: tuple[str, int] | None = None


class EvidenceCard(BaseModel):
    """Facts from the database. The model and the player are shown the same ones."""

    id: str = ""
    # Available only to the checker in this turn, never serialized or taken from prose.
    _plan: PlanFacts | None = PrivateAttr(default=None)
    kind: EvidenceKind
    title: str
    facts: list[str]
    # Item, quest or place name, for opening the matching inspector.
    subject: str | None = None
    url: str | None = None
    # For drawing it. Not shown to the model, so nothing in here backs what it says.
    ui_data: UiData | None = None


@dataclass
class ToolContext:
    """One question from one account, and everything gathered while answering it."""

    account: AccountContext
    now: datetime
    run_id: str | None = None
    quest_page: str | None = None
    note_id: str | None = None
    # Slow and a burden on the wiki, so there are only so many in one answer.
    wiki_requests_left: int = MAX_WIKI_REQUESTS
    item_requests_left: int = 0
    # While nobody knows whether the item that is being looked for exists. None at other times.
    item_checks_left: int | None = None
    # Those that were looked for on the wiki, as ``normalise_name`` has them. Asking again in the
    # same answer gets nowhere: there is only ever less left to ask with.
    items_looked_for: set[str] = field(default_factory=set)
    has_found_item: bool = False
    evidence: list[EvidenceCard] = field(default_factory=list)
    proposals: list[ActionProposal] = field(default_factory=list)

    def count_wiki_request(self) -> None:
        """Before each of them, since the wiki is just as busy when nothing comes of it."""
        if self.item_checks_left is not None:
            if self.item_checks_left <= 0:
                raise EnoughLookedUpError
            self.item_checks_left -= 1
        if self.item_requests_left > 0:
            self.item_requests_left -= 1
            return
        if self.wiki_requests_left <= 0:
            raise EnoughLookedUpError
        self.wiki_requests_left -= 1

    def allow_rest_of_item(self) -> None:
        """The wiki has the item that is being fetched. Only the first in an answer gets more.
        For another there have to be enough left, or asking for some of it would be for nothing."""
        self.item_checks_left = None
        if not self.has_found_item:
            self.has_found_item = True
            self.item_requests_left = MAX_ITEM_REQUESTS
        elif self.wiki_requests_left < MAX_ITEM_REQUESTS:
            raise EnoughLookedUpError

    def cite(self, card: EvidenceCard) -> EvidenceCard:
        """Number a card for citation, reusing the number if it was already shown."""
        for existing in self.evidence:
            if existing.model_copy(update={"id": ""}) == card:
                return existing
        cited = card.model_copy(update={"id": f"E{len(self.evidence) + 1}"})
        self.evidence.append(cited)
        return cited


# Called on a worker thread, where it may read the database. An ``async`` one has only its
# coroutine made there and then runs on the event loop.
ToolHandler = Callable[[ToolContext, Any], list[EvidenceCard] | Awaitable[list[EvidenceCard]]]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    args: type[ToolArgs]
    handler: ToolHandler
    # What the player reads while it runs, with the arguments' names in braces.
    progress: str = "Looking something up"


class AppliedAction(BaseModel):
    """What applying a proposal did, and what it takes to undo it."""

    message: str
    run_id: str | None = None
    wishlist_item_id: str | None = None
    note_id: str | None = None
    # Both None when the change cannot be undone. ``undo`` is private to the handler: the state
    # that was replaced. The version is the changed record's, right after the change.
    undo: dict[str, Any] | None = None
    post_apply_version: int | None = None


class ProposalHandler(Protocol):
    """One kind of change. ``apply`` and ``undo`` run inside the executor's transaction."""

    proposal_type: ProposalType
    description: str
    payload: type[ToolArgs]

    def prepare(self, ctx: ToolContext, payload: Any) -> tuple[str, int | None]:
        """Check it makes sense now; return a summary and the run version it relies on."""
        ...

    def apply(
        self,
        conn: sqlite3.Connection,
        account: AccountContext,
        payload: Any,
        expected_version: int | None,
        now: str,
    ) -> AppliedAction: ...

    def undo(
        self,
        conn: sqlite3.Connection,
        account: AccountContext,
        undo: dict[str, Any],
        post_apply_version: int,
        now: str,
    ) -> AppliedAction:
        """Restore ``undo``, or raise ``StaleVersionError`` if the version has moved on."""
        ...


class _ProposeArgs(ToolArgs):
    proposal_type: str
    payload: dict[str, Any] = Field(default_factory=dict)


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}
        self._proposals: dict[str, ProposalHandler] = {}

    def add_tool(self, tool: Tool) -> None:
        if tool.name in self._tools or tool.name == PROPOSE_TOOL:
            raise ValueError(f"Tool '{tool.name}' is already registered")
        self._tools[tool.name] = tool

    def add_proposal(self, handler: ProposalHandler) -> None:
        if handler.proposal_type in self._proposals:
            raise ValueError(f"Proposal '{handler.proposal_type}' is already registered")
        self._proposals[handler.proposal_type] = handler

    def proposal_handler(self, proposal_type: str) -> ProposalHandler:
        return self._proposals[proposal_type]

    def specs(self) -> list[ToolSpec]:
        specs = [
            ToolSpec(
                name=tool.name,
                description=tool.description,
                parameters=tool.args.model_json_schema(),
            )
            for tool in self._tools.values()
        ]
        if self._proposals:
            specs.append(self._propose_spec())
        return specs

    def progress(self, call: ToolCall) -> str:
        """What a call is about to do, for the player to read."""
        if call.name == PROPOSE_TOOL:
            return "Preparing a suggestion"
        if (tool := self._tools.get(call.name)) is None:
            return "Looking something up"
        # Whatever the model has put there, on one line and not too much of it.
        shown = {
            name: " ".join(str(value).split())[:MAX_PROGRESS_CHARS]
            for name, value in call.arguments.items()
        }
        try:
            return tool.progress.format_map(shown)
        except KeyError:
            return Tool.progress

    async def execute(self, ctx: ToolContext, call: ToolCall) -> ToolResult:
        """Run one call. Every failure becomes an error result the model can react to."""
        try:
            if call.parse_error:
                raise _BadCallError(call.parse_error)
            if call.name == PROPOSE_TOOL:
                content = await asyncio.to_thread(self._propose, ctx, call.arguments)
            else:
                content = await self._look_up(ctx, call)
            return ToolResult(call_id=call.id, name=call.name, content=content)
        except (_BadCallError, WorkbenchError) as exc:
            message = str(exc)
        except ValidationError as exc:
            message = "Invalid arguments: " + "; ".join(
                f"{'.'.join(map(str, error['loc'])) or 'arguments'}: {error['msg']}"
                for error in exc.errors()
            )
        except Exception:
            log.exception("Tool %s failed", call.name)
            message = "The tool failed unexpectedly"
        return ToolResult(call_id=call.id, name=call.name, content=message, is_error=True)

    async def _look_up(self, ctx: ToolContext, call: ToolCall) -> str:
        tool = self._tools.get(call.name)
        if tool is None:
            raise _BadCallError(f"There is no tool called '{call.name}'")
        args = tool.args.model_validate(call.arguments)
        found = await asyncio.to_thread(tool.handler, ctx, args)
        if inspect.isawaitable(found):
            with counting_wiki_requests(ctx.count_wiki_request):
                found = await found
        # Only the current model call sees private note content. The evidence
        # stream and persisted history receive a compact, non-prose card.
        rendered = []
        for card in found:
            if card.kind == "note":
                compact = ctx.cite(card.model_copy(update={"facts": card.facts[:1]}))
                rendered.append(card.model_copy(update={"id": compact.id}))
            else:
                rendered.append(ctx.cite(card))
        return render_cards(rendered)

    def _propose(self, ctx: ToolContext, arguments: dict[str, Any]) -> str:
        args = _ProposeArgs.model_validate(arguments)
        handler = self._proposals.get(args.proposal_type)
        if handler is None:
            raise _BadCallError(f"proposal_type must be one of: {', '.join(self._proposals)}")
        if len(ctx.proposals) >= MAX_PROPOSALS:
            raise _BadCallError("That is enough suggestions for one answer")
        payload = handler.payload.model_validate(args.payload)
        summary, version = handler.prepare(ctx, payload)
        ctx.proposals.append(
            ActionProposal(
                id=str(uuid4()),
                proposal_type=handler.proposal_type,
                payload=payload.model_dump(mode="json"),
                summary=summary,
                account_id=ctx.account.account.id,
                expected_version=version,
            )
        )
        return f"Shown to the player as a button: {summary}. It is not applied unless they click."

    def _propose_spec(self) -> ToolSpec:
        kinds = "\n".join(
            f"- {handler.proposal_type}: {handler.description} "
            f"payload schema: {json.dumps(_compact_schema(handler.payload))}"
            for handler in self._proposals.values()
        )
        return ToolSpec(
            name=PROPOSE_TOOL,
            description=(
                "Offer the player a one-click change to their workspace — creating, adding to, "
                "updating, removing from, or reorganizing notes/plans, or tracking quests and "
                f"items. Kinds:\n{kinds}"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "proposal_type": {"type": "string", "enum": list(self._proposals)},
                    "payload": {"type": "object"},
                },
                "required": ["proposal_type", "payload"],
                "additionalProperties": False,
            },
        )


class _BadCallError(Exception):
    pass


def render_cards(cards: list[EvidenceCard]) -> str:
    if not cards:
        return "Nothing found."
    return "\n\n".join(
        "\n".join([f"[{card.id}] {card.title}", *(f"- {fact}" for fact in card.facts)])
        for card in cards
    )


def _compact_schema(model: type[BaseModel]) -> dict[str, Any]:
    schema = model.model_json_schema()
    # Retain nested definitions so array item references remain resolvable.
    return {k: v for k, v in schema.items() if k not in ("title", "description")}
