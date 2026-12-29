"""Conversations with the AI: kept per character, and answered as a stream of events."""

import asyncio
from collections.abc import AsyncIterator

from fastapi import APIRouter, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, RootModel
from starlette.types import Receive, Scope, Send

from rs3_workbench.api.deps import AccountDep
from rs3_workbench.api.routes import ServicesDep
from rs3_workbench.api.security import is_direct_loopback
from rs3_workbench.core.view import View
from rs3_workbench.llm.chat import ChatEvent, LookupSubject
from rs3_workbench.llm.proposals import ExecutionResult
from rs3_workbench.llm.threads import ChatThread, ThreadMessage
from rs3_workbench.modules.notes import store
from rs3_workbench.modules.notes.models import Key

router = APIRouter(prefix="/chat", tags=["chat"])


class ThreadDetail(View):
    thread: ChatThread
    messages: list[ThreadMessage]
    # What was already done with the suggestions in it.
    outcomes: list[ExecutionResult]


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000, pattern=r"\S")
    # None starts a new thread.
    thread_id: str | None = None
    # The run on screen, so "what's next?" means something.
    run_id: str | None = None
    quest_page: str | None = Field(None, min_length=1, max_length=150, pattern=r"\S")
    note_id: Key | None = None
    lookup_subject: LookupSubject | None = None


class ChatStreamEvent(RootModel[ChatEvent]):
    """The data of one server-sent event. Its ``type`` is also the event's name."""


class EventStream(StreamingResponse):
    media_type = "text/event-stream"

    def __init__(self, events: AsyncIterator[ChatEvent | None], work: asyncio.Task[None]) -> None:
        super().__init__(
            _frames(events),
            # Nothing on the way may keep it, or hold it back until there is more of it.
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )
        self._work = work

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Cancelled before it has begun, it couldn't say anymore that there will be no answer.
        await asyncio.sleep(0)
        try:
            await super().__call__(scope, receive, send)
        finally:
            # However this ended. If nobody is listening any more, nothing is left to be written.
            self._work.cancel()


async def _frames(events: AsyncIterator[ChatEvent | None]) -> AsyncIterator[str]:
    async for event in events:
        if event is None:
            yield ": still here\n\n"
        else:
            yield f"event: {event.type}\ndata: {event.model_dump_json()}\n\n"


@router.get("/threads")
def list_threads(services: ServicesDep, ctx: AccountDep) -> list[ChatThread]:
    return services.threads.list_threads(ctx)


@router.get("/threads/{thread_id}")
def read_thread(services: ServicesDep, ctx: AccountDep, thread_id: str) -> ThreadDetail:
    thread, messages = services.threads.read(ctx, thread_id)
    proposals = [proposal.id for message in messages for proposal in message.proposals]
    outcomes = services.proposals.outcomes(ctx.account.id, proposals)
    return ThreadDetail(thread=thread, messages=messages, outcomes=outcomes)


@router.delete("/threads/{thread_id}", status_code=204)
def delete_thread(services: ServicesDep, ctx: AccountDep, thread_id: str) -> Response:
    services.threads.delete(ctx, thread_id)
    return Response(status_code=204)


@router.post(
    "/stream",
    status_code=200,  # which FastAPI can't tell from a class of our own
    response_class=EventStream,
    responses={200: {"model": ChatStreamEvent, "description": "Server-sent events"}},
)
async def stream(
    services: ServicesDep, ctx: AccountDep, request: Request, body: ChatRequest
) -> EventStream:
    """Ask something. The answer is told as it comes: first ``thread``, last ``done``.

    Whatever is wrong with the request itself is answered with an ordinary error instead.
    Closing the connection stops the model; what there was of the answer is kept.
    """
    if body.note_id:
        with services.workspace.read() as conn:
            store.require(conn, ctx.account.id, body.note_id)
    profile = services.providers.profile()
    provider = services.providers.adapter(profile)
    turn = await asyncio.to_thread(
        services.chat.begin,
        ctx,
        body.message,
        thread_id=body.thread_id,
        run_id=body.run_id,
        quest_page=body.quest_page,
        note_id=body.note_id,
        subject=body.lookup_subject,
    )
    work = services.start_background(
        services.chat.answer(
            turn,
            provider,
            model=profile.model,
            enable_thinking=profile.enable_thinking,
            is_local_request=is_direct_loopback(request),
        )
    )
    return EventStream(turn.events(), work)
