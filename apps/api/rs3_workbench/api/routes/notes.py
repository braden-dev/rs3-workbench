"""Notes are always personal. AccountDep authorizes the named character first."""

from typing import Annotated

from fastapi import APIRouter, Query, Response

from rs3_workbench.api.deps import AccountDep
from rs3_workbench.api.routes import ServicesDep
from rs3_workbench.clock import iso
from rs3_workbench.errors import NotFoundError
from rs3_workbench.modules.notes import plans, store
from rs3_workbench.modules.notes.live import Live
from rs3_workbench.modules.notes.models import (
    AddStep,
    ChangeStep,
    Generate,
    Key,
    Note,
    NoteDraft,
    NotePatch,
    Reorder,
    Summary,
    Target,
    Text,
)

router = APIRouter(prefix="/notes", tags=["notes"])
Search = Annotated[Text, Query(max_length=200)]


@router.get("")
def library(
    services: ServicesDep, ctx: AccountDep, include_archived: bool = False, q: Search = ""
) -> list[Summary]:
    with services.workspace.read() as conn:
        return Live(conn, services.knowledge, ctx).library(include_archived, q)


@router.get("/link-targets")
def targets(services: ServicesDep, ctx: AccountDep, q: Search = "") -> list[Target]:
    with services.workspace.read() as conn, services.knowledge.read() as db:
        return plans.targets(conn, db, ctx, q)


@router.get("/milestones")
def milestones(services: ServicesDep, ctx: AccountDep) -> list[Generate]:
    return [
        Generate(kind="milestone", target_key=u.title, skill=u.skill)
        for u in services.skilling_unlocks
    ]


@router.post("", status_code=201)
def create(services: ServicesDep, ctx: AccountDep, body: NoteDraft) -> Note:
    with services.workspace.write() as conn:
        nid = store.create(conn, ctx.account.id, body, iso(services.clock()))
        return Live(conn, services.knowledge, ctx).read(nid)


@router.post("/generate", status_code=201)
def generate(services: ServicesDep, ctx: AccountDep, body: Generate) -> Note:
    with services.knowledge.read() as db:
        draft = plans.starter(db, ctx, services.skilling_unlocks, body)
    return create(services, ctx, draft)


@router.get("/{note_id}")
def read(services: ServicesDep, ctx: AccountDep, note_id: Key) -> Note:
    with services.workspace.read() as conn:
        return Live(conn, services.knowledge, ctx).read(note_id)


def _edit(
    services: ServicesDep,
    ctx: AccountDep,
    nid: str,
    body: NotePatch | AddStep | ChangeStep | Reorder,
    sid: str | None = None,
) -> Note:
    with services.workspace.write() as conn:
        store.edit(conn, ctx, nid, body, iso(services.clock()), sid)
        return Live(conn, services.knowledge, ctx).read(nid)


@router.patch("/{note_id}")
def patch(services: ServicesDep, ctx: AccountDep, note_id: Key, body: NotePatch) -> Note:
    return _edit(services, ctx, note_id, body)


@router.delete("/{note_id}", status_code=204)
def delete(services: ServicesDep, ctx: AccountDep, note_id: Key, expected_version: int) -> Response:
    with services.workspace.write() as conn:
        store.delete(conn, ctx.account.id, note_id, expected_version)
    return Response(status_code=204)


@router.post("/{note_id}/steps", status_code=201)
def add_step(services: ServicesDep, ctx: AccountDep, note_id: Key, body: AddStep) -> Note:
    return _edit(services, ctx, note_id, body)


@router.put("/{note_id}/steps/reorder")
def reorder(services: ServicesDep, ctx: AccountDep, note_id: Key, body: Reorder) -> Note:
    return _edit(services, ctx, note_id, body)


@router.patch("/{note_id}/steps/{step_id}")
def change_step(
    services: ServicesDep, ctx: AccountDep, note_id: Key, step_id: Key, body: ChangeStep
) -> Note:
    return _edit(services, ctx, note_id, body, step_id)


@router.delete("/{note_id}/steps/{step_id}")
def remove_step(
    services: ServicesDep, ctx: AccountDep, note_id: Key, step_id: Key, expected_version: int
) -> Note:
    with services.workspace.write() as conn:
        draft = store.snapshot(conn, ctx.account.id, note_id, expected_version)
        remaining = [s for s in draft.steps if s.id != step_id]
        if len(remaining) == len(draft.steps):
            raise NotFoundError("Unknown step")
        draft.steps = remaining
        store.save(conn, ctx.account.id, note_id, draft, iso(services.clock()))
        return Live(conn, services.knowledge, ctx).read(note_id)
