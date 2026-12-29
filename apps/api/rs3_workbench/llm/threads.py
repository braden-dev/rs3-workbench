"""Conversations as they are kept. Each belongs to one character, and to nobody else in the group:
what somebody asks is their own business."""

import json
import sqlite3
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field, TypeAdapter

from rs3_workbench.clock import Clock, iso, utcnow
from rs3_workbench.core.accounts import AccountContext, load_context
from rs3_workbench.core.view import View
from rs3_workbench.db.connection import Database
from rs3_workbench.errors import NotFoundError
from rs3_workbench.llm.events import ToolFinished
from rs3_workbench.llm.schemas import ActionProposal
from rs3_workbench.llm.tool_registry import EvidenceCard

MAX_TITLE_CHARS = 60
NEVER_FINISHED = "This answer was never finished"


class ChatThread(View):
    id: str
    account_id: str
    run_id: str | None = None
    title: str
    created_at: str
    updated_at: str


class ThreadMessage(View):
    id: str
    role: Literal["user", "assistant"]
    content: str
    # The rest is only ever there for answers.
    reply_to_id: str | None = None
    # Still being written. Nothing of it is here until it has been checked.
    is_pending: bool = False
    tool_events: list[ToolFinished] = Field(default_factory=list)
    cards: list[EvidenceCard] = Field(default_factory=list)
    proposals: list[ActionProposal] = Field(default_factory=list)
    cited: list[str] = Field(default_factory=list)
    error: str | None = None
    created_at: str


class ThreadStore:
    def __init__(self, workspace: Database, clock: Clock = utcnow) -> None:
        self._db = workspace
        self._clock = clock

    def list_threads(self, ctx: AccountContext) -> list[ChatThread]:
        """The ones last added to come first."""
        with self._db.read() as conn:
            rows = conn.execute(
                "SELECT * FROM chat_threads WHERE account_id = ?"
                " ORDER BY updated_at DESC, rowid DESC",
                (ctx.account.id,),
            )
            return [ChatThread(**dict(row)) for row in rows]

    def read(self, ctx: AccountContext, thread_id: str) -> tuple[ChatThread, list[ThreadMessage]]:
        with self._db.read() as conn:
            return _thread(conn, ctx, thread_id), _messages(conn, thread_id)

    def delete(self, ctx: AccountContext, thread_id: str) -> None:
        with self._db.write() as conn:
            _thread(conn, ctx, thread_id)
            conn.execute("DELETE FROM chat_threads WHERE id = ?", (thread_id,))

    def add_question(
        self, ctx: AccountContext, thread_id: str | None, question: str, run_id: str | None
    ) -> tuple[ChatThread, ThreadMessage, str, list[ThreadMessage]]:
        """Adds to a thread, or to a new one, and keeps the place after it for the answer: another
        question can come before that is there. Returns the answer's id, and what was there before.
        """
        now = iso(self._clock())
        with self._db.write() as conn:
            load_context(conn, ctx.account.id)  # it may have been deleted just now
            if thread_id is None:
                thread_id = str(uuid4())
                conn.execute(
                    "INSERT INTO chat_threads (id, account_id, run_id, title, created_at,"
                    " updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (thread_id, ctx.account.id, run_id, _title(question), now, now),
                )
                earlier = []
            else:
                _thread(conn, ctx, thread_id)
                earlier = _messages(conn, thread_id)
                conn.execute(
                    "UPDATE chat_threads SET run_id = coalesce(?, run_id), updated_at = ?"
                    " WHERE id = ?",
                    (run_id, now, thread_id),
                )
            message = ThreadMessage(id=str(uuid4()), role="user", content=question, created_at=now)
            answer = ThreadMessage(
                id=str(uuid4()),
                role="assistant",
                content="",
                reply_to_id=message.id,
                is_pending=True,
                created_at=now,
            )
            for new in (message, answer):
                conn.execute(
                    "INSERT INTO chat_messages (id, thread_id, role, content, reply_to_id,"
                    " is_pending, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        new.id,
                        thread_id,
                        new.role,
                        new.content,
                        new.reply_to_id,
                        new.is_pending,
                        new.created_at,
                    ),
                )
            return _thread(conn, ctx, thread_id), message, answer.id, earlier

    def finish_answer(self, ctx: AccountContext, thread_id: str, answer: ThreadMessage) -> bool:
        """Fills in the one with this id. False if the thread was deleted in the meantime."""
        lists = {name: kind.dump_json(getattr(answer, name)) for name, kind in _LISTS.items()}
        with self._db.write() as conn:
            try:
                _thread(conn, ctx, thread_id)
            except NotFoundError:
                return False
            conn.execute(
                "UPDATE chat_messages SET content = ?, tool_events_json = ?, cards_json = ?,"
                " proposals_json = ?, cited_json = ?, error = ?, created_at = ?, is_pending = 0"
                " WHERE id = ? AND thread_id = ? AND is_pending",
                (
                    answer.content,
                    lists["tool_events"].decode(),
                    lists["cards"].decode(),
                    lists["proposals"].decode(),
                    json.dumps(answer.cited),
                    answer.error,
                    answer.created_at,
                    answer.id,
                    thread_id,
                ),
            )
            conn.execute(
                "UPDATE chat_threads SET updated_at = ? WHERE id = ?",
                (answer.created_at, thread_id),
            )
            return True

    def give_up_pending(self) -> None:
        """For the start of the program, when nobody can be writing an answer yet: whatever is
        still waiting for one was left behind by a crash."""
        with self._db.write() as conn:
            conn.execute(
                "UPDATE chat_messages SET is_pending = 0, error = ? WHERE is_pending",
                (NEVER_FINISHED,),
            )


def _title(question: str) -> str:
    line = " ".join(question.split())
    if len(line) <= MAX_TITLE_CHARS:
        return line
    return line[: MAX_TITLE_CHARS - 1].rstrip() + "…"


def _thread(conn: sqlite3.Connection, ctx: AccountContext, thread_id: str) -> ChatThread:
    row = conn.execute(
        "SELECT * FROM chat_threads WHERE id = ? AND account_id = ?", (thread_id, ctx.account.id)
    ).fetchone()
    # Another character's is reported as missing, so that ids give nothing away.
    if row is None:
        raise NotFoundError("Unknown conversation", thread_id=thread_id)
    return ChatThread(**dict(row))


_LISTS: dict[str, TypeAdapter[list[BaseModel]]] = {
    "tool_events": TypeAdapter(list[ToolFinished]),
    "cards": TypeAdapter(list[EvidenceCard]),
    "proposals": TypeAdapter(list[ActionProposal]),
}


def _messages(conn: sqlite3.Connection, thread_id: str) -> list[ThreadMessage]:
    # In the order in which they were added, so each answer comes right after its question.
    rows = conn.execute(
        "SELECT * FROM chat_messages WHERE thread_id = ? ORDER BY rowid", (thread_id,)
    )
    return [
        ThreadMessage(
            id=row["id"],
            role=row["role"],
            content=row["content"],
            reply_to_id=row["reply_to_id"],
            is_pending=row["is_pending"],
            **{name: kind.validate_json(row[f"{name}_json"]) for name, kind in _LISTS.items()},
            cited=json.loads(row["cited_json"]),
            error=row["error"],
            created_at=row["created_at"],
        )
        for row in rows
    ]
