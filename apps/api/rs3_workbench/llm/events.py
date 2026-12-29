"""What happens while a question is being answered, in the order in which it does."""

from collections.abc import Callable
from typing import Annotated, Literal

from pydantic import Field

from rs3_workbench.core.view import View
from rs3_workbench.llm.schemas import ActionProposal
from rs3_workbench.llm.tool_registry import EvidenceCard


class ToolStarted(View):
    type: Literal["tool_start"] = "tool_start"
    id: str
    name: str
    label: str


class ToolFinished(View):
    type: Literal["tool_done"] = "tool_done"
    id: str
    name: str
    label: str
    is_error: bool = False


class CardFound(View):
    type: Literal["card"] = "card"
    card: EvidenceCard


class ProposalMade(View):
    """Only once the answer is there to explain it."""

    type: Literal["proposal"] = "proposal"
    proposal: ActionProposal


class TextDelta(View):
    """More of the answer, just as the model wrote it. Nothing in it has been checked yet."""

    type: Literal["text_delta"] = "text_delta"
    text: str


class TextReplaced(View):
    """All that was sent of the text so far makes way for this, which may be nothing."""

    type: Literal["replace_text"] = "replace_text"
    text: str


AnswerEvent = Annotated[
    ToolStarted | ToolFinished | CardFound | ProposalMade | TextDelta | TextReplaced,
    Field(discriminator="type"),
]
Emit = Callable[[AnswerEvent], None]
