"""A conversation, one question at a time, told as it happens.

A question is stored before anything is done about it, along with the place for its answer. That is
filled in once the answer has been checked against the evidence, whatever was asked meanwhile. An
answer that nobody waits for any more is stopped, and what there was of it is checked and stored
all the same: coming back to a thread never shows more than was supported, nor a question with
nothing under it.
"""

import asyncio
import logging
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from rs3_workbench.clock import Clock, iso, utcnow
from rs3_workbench.core.accounts import AccountContext
from rs3_workbench.core.runs import RunEngine
from rs3_workbench.core.view import View
from rs3_workbench.llm.events import (
    AnswerEvent,
    CardFound,
    ProposalMade,
    TextDelta,
    TextReplaced,
    ToolFinished,
    ToolStarted,
)
from rs3_workbench.llm.grounding import ground
from rs3_workbench.llm.orchestrator import AgentOrchestrator
from rs3_workbench.llm.ports import LLMPort
from rs3_workbench.llm.schemas import ChatMessage
from rs3_workbench.llm.threads import ChatThread, ThreadMessage, ThreadStore
from rs3_workbench.llm.tool_registry import EvidenceCard

log = logging.getLogger(__name__)

# Three questions and their answers.
MAX_HISTORY = 6
MAX_HISTORY_CHARS = 2000
# Often enough for whatever sits in between to see that the connection isn't dead.
KEEP_ALIVE_S = 10.0
STOPPED = "Stopped before it was finished"
_CITATIONS = re.compile(r"\s*\[\s*E\d+(?:\s*,\s*E\d+)*\s*\]")


class LookupSubject(BaseModel):
    """What the player has open beside the chat."""

    kind: Literal["item", "place"]
    name: str = Field(min_length=1, max_length=200)

    def describe(self) -> str:
        return f"the {self.kind} “{' '.join(self.name.split())}”"


class ThreadOpened(View):
    """Always first: where the question was stored, and under which id its answer will be."""

    type: Literal["thread"] = "thread"
    thread: ChatThread
    question: ThreadMessage
    answer_id: str


class AnswerFailed(View):
    """What went wrong. The facts that were found still follow, with ``done``."""

    type: Literal["error"] = "error"
    message: str


class AnswerDone(View):
    """Always last: the answer as it was stored, whatever was sent of it before."""

    type: Literal["done"] = "done"
    message: ThreadMessage


# All of them in one place, for the published schema.
ChatEvent = Annotated[
    ThreadOpened
    | ToolStarted
    | ToolFinished
    | CardFound
    | ProposalMade
    | TextDelta
    | TextReplaced
    | AnswerFailed
    | AnswerDone,
    Field(discriminator="type"),
]


@dataclass
class ChatTurn:
    """One question being answered, and what has come of it so far."""

    ctx: AccountContext
    thread: ChatThread
    question: ThreadMessage
    answer_id: str
    earlier: list[ThreadMessage]
    run_id: str | None
    subject: LookupSubject | None
    quest_page: str | None = None
    note_id: str | None = None
    text: str = ""
    cards: list[EvidenceCard] = field(default_factory=list)
    tool_events: list[ToolFinished] = field(default_factory=list)
    _queue: "asyncio.Queue[ChatEvent | None]" = field(default_factory=asyncio.Queue)

    def note(self, event: AnswerEvent) -> None:
        match event:
            case TextDelta():
                self.text += event.text
            case TextReplaced():
                self.text = event.text
            case CardFound():
                self.cards.append(event.card)
            case ToolFinished():
                self.tool_events.append(event)
        self.tell(event)

    def tell(self, event: ChatEvent) -> None:
        self._queue.put_nowait(event)

    def close(self) -> None:
        self._queue.put_nowait(None)

    async def events(self) -> AsyncIterator[ChatEvent | None]:
        """Until it is over. None is only a sign of life."""
        while True:
            try:
                event = await asyncio.wait_for(self._queue.get(), KEEP_ALIVE_S)
            except TimeoutError:
                yield None
                continue
            if event is None:
                return
            yield event


class ChatService:
    def __init__(
        self,
        threads: ThreadStore,
        orchestrator: AgentOrchestrator,
        runs: RunEngine,
        clock: Clock = utcnow,
    ) -> None:
        self._threads = threads
        self._orchestrator = orchestrator
        self._runs = runs
        self._clock = clock

    def begin(
        self,
        ctx: AccountContext,
        question: str,
        *,
        thread_id: str | None = None,
        run_id: str | None = None,
        quest_page: str | None = None,
        note_id: str | None = None,
        subject: LookupSubject | None = None,
    ) -> ChatTurn:
        """Stores the question. Raises ``NotFoundError`` for a thread or a run that isn't theirs."""
        if run_id is not None:
            self._runs.get(ctx, run_id)
        thread, message, answer_id, earlier = self._threads.add_question(
            ctx, thread_id, question, run_id
        )
        turn = ChatTurn(
            ctx, thread, message, answer_id, earlier, run_id, subject, quest_page, note_id
        )
        turn.tell(ThreadOpened(thread=thread, question=message, answer_id=answer_id))
        return turn

    async def answer(
        self,
        turn: ChatTurn,
        provider: LLMPort,
        *,
        model: str = "",
        enable_thinking: bool = False,
        is_local_request: bool = False,
    ) -> None:
        """Answers it to the end, or until this is cancelled. Either way something is stored."""
        try:
            result = await self._orchestrator.ask(
                turn.ctx,
                turn.question.content,
                provider,
                model=model,
                enable_thinking=enable_thinking,
                run_id=turn.run_id,
                quest_page=turn.quest_page,
                note_id=turn.note_id,
                is_local_request=is_local_request,
                history=_history(turn.earlier),
                on_screen=turn.subject.describe() if turn.subject else None,
                emit=turn.note,
            )
            message = self._message(turn)
            message.content, message.cited = result.text, result.cited
            message.proposals, message.error = result.proposals, result.error
        except asyncio.CancelledError:
            message = self._unfinished(turn, STOPPED)
        except Exception:
            log.exception("Answering in thread %s failed", turn.thread.id)
            message = self._unfinished(turn, "The answer could not be finished")
        try:
            await self._finish(turn, message)
        finally:
            turn.close()

    async def _finish(self, turn: ChatTurn, message: ThreadMessage) -> None:
        if message.error:
            turn.tell(AnswerFailed(message=message.error))
        await asyncio.to_thread(self._threads.finish_answer, turn.ctx, turn.thread.id, message)
        turn.tell(AnswerDone(message=message))

    def _message(self, turn: ChatTurn) -> ThreadMessage:
        return ThreadMessage(
            id=turn.answer_id,
            role="assistant",
            content="",
            reply_to_id=turn.question.id,
            tool_events=turn.tool_events,
            cards=turn.cards,
            created_at=iso(self._clock()),
        )

    def _unfinished(self, turn: ChatTurn, reason: str) -> ThreadMessage:
        # The last word may be half a word, or the first digits of a figure.
        whole_words = re.sub(r"\S+$", "", turn.text)
        before = [m.content for m in turn.earlier if m.role == "user"][-1:]
        answer = ground(whole_words, turn.cards, "\n".join((turn.question.content, *before)))
        message = self._message(turn)
        message.content, message.cited, message.error = answer.text, answer.cited, reason
        return message


def _history(earlier: list[ThreadMessage]) -> list[ChatMessage]:
    """The last few exchanges in the model's terms, each question with its own answer after it:
    there are models that accept nothing else."""
    answers = {m.reply_to_id: m.content for m in earlier if m.role == "assistant"}
    history: list[ChatMessage] = []
    for message in earlier:
        if message.role == "user":
            # The ids are those of cards that aren't there any more.
            answer = _CITATIONS.sub("", answers.get(message.id, ""))[:MAX_HISTORY_CHARS]
            history += [
                ChatMessage(role="user", text=message.content[:MAX_HISTORY_CHARS]),
                ChatMessage(role="assistant", text=answer or _NO_ANSWER),
            ]
    return history[-MAX_HISTORY:]


_NO_ANSWER = "(No answer was given.)"
