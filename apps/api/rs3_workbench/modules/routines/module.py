"""Daily and weekly routines, and the World Pulse."""

from datetime import datetime

from fastapi import APIRouter, Response
from pydantic import BaseModel

from rs3_workbench.api.deps import AccountDep
from rs3_workbench.clock import parse_iso
from rs3_workbench.llm.tool_registry import EvidenceCard, Tool, ToolArgs, ToolContext, ToolRegistry
from rs3_workbench.modules.base import PulseCard, RequestContext
from rs3_workbench.modules.routines.pulse import pulse_cards
from rs3_workbench.modules.routines.tracker import (
    Routine,
    RoutineBoard,
    RoutineDraft,
    RoutineTracker,
)
from rs3_workbench.modules.routines.voice_of_seren import VoiceOfSerenService


class ProgressRequest(BaseModel):
    count: int
    reset_key: str


class _NoArgs(ToolArgs):
    pass


class RoutinesModule:
    module_id = "routines"
    display_name = "Routines"
    description = "Daily and weekly checklists on UTC resets, plus what's live in the world."

    def __init__(self, tracker: RoutineTracker, voice: VoiceOfSerenService) -> None:
        self._tracker = tracker
        self._voice = voice

    def register_routes(self, router: APIRouter) -> None:
        tracker = self._tracker

        @router.get("/routines")
        def boards(ctx: AccountDep) -> list[RoutineBoard]:
            return tracker.boards(ctx)

        @router.put("/routines/{routine_id}/progress")
        def set_progress(ctx: AccountDep, routine_id: str, request: ProgressRequest) -> Routine:
            return tracker.set_count(ctx, routine_id, request.count, request.reset_key)

        @router.post("/routines", status_code=201)
        def add_custom(ctx: AccountDep, draft: RoutineDraft) -> Routine:
            return tracker.add_custom(ctx, draft)

        @router.delete("/routines/{routine_id}", status_code=204)
        def delete_custom(ctx: AccountDep, routine_id: str) -> Response:
            tracker.delete_custom(ctx, routine_id)
            return Response(status_code=204)

    def register_tools(self, registry: ToolRegistry) -> None:
        registry.add_tool(
            Tool(
                "get_routines",
                "This character's daily and weekly checklists, with what is still open.",
                _NoArgs,
                self._lookup,
            )
        )

    def _lookup(self, ctx: ToolContext, args: _NoArgs) -> list[EvidenceCard]:
        return [
            EvidenceCard(
                kind="routine",
                title=f"{board.cadence.capitalize()} routines",
                facts=[_reset_time(parse_iso(board.resets_at), ctx.now)]
                + [
                    f"{routine.title}: {routine.count}/{routine.target_count}"
                    + (f" (requires {routine.requirement})" if routine.requirement else "")
                    for routine in board.routines
                ],
            )
            for board in self._tracker.boards(ctx.account)
        ]

    async def refresh(self) -> None:
        await self._voice.refresh_if_stale()

    def get_pulse_cards(self, ctx: RequestContext) -> list[PulseCard]:
        return pulse_cards(ctx.account.policy, ctx.now, self._voice.current(ctx.now))


def _reset_time(reset: datetime, now: datetime) -> str:
    minutes = max(0, int((reset - now).total_seconds() // 60))
    hours, minutes = divmod(minutes, 60)
    parts = [
        f"{n} {unit}{'s' if n != 1 else ''}"
        for n, unit in [(hours, "hour"), (minutes, "minute")]
        if n
    ]
    left = " ".join(parts) or "less than a minute"
    return f"Resets {reset:%A, %d %B %Y at %H:%M UTC} (in {left})"
