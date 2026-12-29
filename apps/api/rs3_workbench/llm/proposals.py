"""Applying a proposal at most once, and undoing it."""

import json
import sqlite3
from hashlib import sha256
from typing import Any, Literal

from pydantic import BaseModel

from rs3_workbench.clock import Clock, iso, utcnow
from rs3_workbench.core.accounts import load_context
from rs3_workbench.db.connection import Database
from rs3_workbench.errors import (
    ConflictError,
    InvalidStateError,
    NotFoundError,
    StaleVersionError,
    ValidationFailedError,
)
from rs3_workbench.llm.schemas import ActionProposal
from rs3_workbench.llm.tool_registry import AppliedAction, ToolRegistry

Operation = Literal["apply", "undo"]
_LATEST_FIRST: tuple[Operation, ...] = ("undo", "apply")


class ExecutionResult(BaseModel):
    proposal_id: str
    operation: Operation
    message: str
    run_id: str | None = None
    wishlist_item_id: str | None = None
    note_id: str | None = None
    # Version of the changed record right after applying. Undo hands it back, which is how an
    # edit made since then is noticed. None when there is nothing to undo.
    post_apply_version: int | None = None
    # True when this had already been done and nothing happened this time.
    replayed: bool = False


class _Stored(BaseModel):
    proposal_type: str
    request_hash: str
    action: AppliedAction


class ProposalExecutor:
    """The change and the record of it commit in one ``workspace.db`` transaction, so a
    double click, a retry or a crash can't apply the same proposal twice.

    Records belong to the character that acted: nobody can replay or undo another's.
    """

    def __init__(self, workspace: Database, registry: ToolRegistry, clock: Clock = utcnow) -> None:
        self._db = workspace
        self._registry = registry
        self._clock = clock

    def apply(self, actor_id: str, proposal: ActionProposal) -> ExecutionResult:
        if proposal.account_id != actor_id:
            raise ValidationFailedError("This suggestion was made for a different character")
        handler = self._registry.proposal_handler(proposal.proposal_type)
        payload = handler.payload.model_validate(proposal.payload)
        digest = _digest(proposal.proposal_type, proposal.payload, proposal.expected_version)
        now = iso(self._clock())
        with self._db.write() as conn:
            actor = load_context(conn, actor_id)
            if stored := _load(conn, actor_id, proposal.id, "apply"):
                if stored.request_hash != digest:
                    raise ConflictError("This suggestion was already applied with other contents")
                return _result(proposal.id, "apply", stored.action, replayed=True)
            action = handler.apply(conn, actor, payload, proposal.expected_version, now)
            record = _Stored(
                proposal_type=proposal.proposal_type, request_hash=digest, action=action
            )
            _store(conn, actor_id, proposal.id, "apply", record, now)
        return _result(proposal.id, "apply", action)

    def outcomes(self, actor_id: str, proposal_ids: list[str]) -> list[ExecutionResult]:
        """What became of those that something was done with: the last thing."""
        results = []
        with self._db.read() as conn:
            for proposal_id in proposal_ids:
                for operation in _LATEST_FIRST:
                    if stored := _load(conn, actor_id, proposal_id, operation):
                        results.append(
                            _result(proposal_id, operation, stored.action, replayed=True)
                        )
                        break
        return results

    def undo(self, actor_id: str, proposal_id: str, post_apply_version: int) -> ExecutionResult:
        """Put back what applying a proposal replaced, unless it has changed since."""
        now = iso(self._clock())
        with self._db.write() as conn:
            actor = load_context(conn, actor_id)
            applied = _load(conn, actor_id, proposal_id, "apply")
            if applied is None:
                raise NotFoundError("That suggestion has not been applied")
            version, before = applied.action.post_apply_version, applied.action.undo
            if version is None or before is None:
                raise InvalidStateError("That change cannot be undone")
            if version != post_apply_version:
                raise StaleVersionError(
                    "This has changed since the suggestion was applied",
                    expected_version=post_apply_version,
                    current_version=version,
                )
            if stored := _load(conn, actor_id, proposal_id, "undo"):
                return _result(proposal_id, "undo", stored.action, replayed=True)
            handler = self._registry.proposal_handler(applied.proposal_type)
            action = handler.undo(conn, actor, before, version, now)
            record = applied.model_copy(update={"action": action})
            _store(conn, actor_id, proposal_id, "undo", record, now)
        return _result(proposal_id, "undo", action)


def _digest(*parts: Any) -> str:
    return sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def _load(
    conn: sqlite3.Connection, actor_id: str, proposal_id: str, operation: Operation
) -> _Stored | None:
    row = conn.execute(
        "SELECT * FROM proposal_executions"
        " WHERE actor_account_id = ? AND proposal_id = ? AND operation = ?",
        (actor_id, proposal_id, operation),
    ).fetchone()
    if row is None:
        return None
    return _Stored(
        proposal_type=row["proposal_type"],
        request_hash=row["request_hash"],
        action=AppliedAction.model_validate_json(row["result_json"]),
    )


def _store(
    conn: sqlite3.Connection,
    actor_id: str,
    proposal_id: str,
    operation: Operation,
    record: _Stored,
    now: str,
) -> None:
    conn.execute(
        "INSERT INTO proposal_executions (actor_account_id, proposal_id, operation,"
        " proposal_type, request_hash, result_json, executed_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            actor_id,
            proposal_id,
            operation,
            record.proposal_type,
            record.request_hash,
            record.action.model_dump_json(),
            now,
        ),
    )


def _result(
    proposal_id: str, operation: Operation, action: AppliedAction, *, replayed: bool = False
) -> ExecutionResult:
    return ExecutionResult(
        proposal_id=proposal_id,
        operation=operation,
        message=action.message,
        run_id=action.run_id,
        note_id=action.note_id,
        wishlist_item_id=action.wishlist_item_id,
        post_apply_version=action.post_apply_version,
        replayed=replayed,
    )
