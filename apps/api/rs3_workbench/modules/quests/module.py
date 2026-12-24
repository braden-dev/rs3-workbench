"""Quest runs from the wiki's quick guides."""

from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from rs3_workbench.adapters.wiki_pages import QuickGuide
from rs3_workbench.api.deps import AccountDep
from rs3_workbench.core.runs import PreviewApproval, ReconcileReport, Run
from rs3_workbench.llm.tool_registry import EvidenceCard, Tool, ToolArgs, ToolContext, ToolRegistry
from rs3_workbench.modules.base import PulseCard, RequestContext
from rs3_workbench.modules.quests.service import (
    LaunchRequest,
    PrepReport,
    QuestService,
    QuestSummary,
)

QuestName = Annotated[str, Query(min_length=1, max_length=150)]


class RefreshRequest(BaseModel):
    expected_version: int
    # Copied from the report being confirmed. Without it, nothing that loses a tick is written.
    approval: PreviewApproval | None = None


class QuestArgs(ToolArgs):
    quest: str = Field(min_length=1, max_length=150)


class QuestsModule:
    module_id = "quests"
    display_name = "Quests"
    description = "Follow quick guides step by step, with requirements checked per character."

    def __init__(self, service: QuestService) -> None:
        self._service = service

    def register_routes(self, router: APIRouter) -> None:
        service = self._service

        @router.get("/quests")
        def search(
            ctx: AccountDep, q: Annotated[str, Query(max_length=100)] = ""
        ) -> list[QuestSummary]:
            return service.search(ctx, q)

        # Wiki titles contain slashes and apostrophes, so they travel as query parameters.
        @router.get("/quests/guide")
        async def guide(quest: QuestName) -> QuickGuide:
            return await service.guide(quest)

        @router.get("/quests/prep")
        async def prep(ctx: AccountDep, quest: QuestName) -> PrepReport:
            return service.prep(ctx, await service.guide(quest))

        @router.post("/quests/launch", status_code=201)
        async def launch(ctx: AccountDep, request: LaunchRequest) -> Run:
            return await service.launch(ctx, request)

        @router.get("/quests/runs/{run_id}/prep")
        def prep_for_run(ctx: AccountDep, run_id: str) -> PrepReport:
            return service.prep_for_run(ctx, run_id)

        @router.post("/quests/runs/{run_id}/refresh-guide")
        async def refresh_guide(
            ctx: AccountDep, run_id: str, request: RefreshRequest
        ) -> ReconcileReport:
            return await service.refresh_run(
                ctx, run_id, request.expected_version, request.approval
            )

    def register_tools(self, registry: ToolRegistry) -> None:
        registry.add_tool(
            Tool(
                "get_quest_requirements",
                "What a quest needs (skills, items, fights) and what this character meets.",
                QuestArgs,
                self.lookup_quest,
            )
        )

    def lookup_quest(self, ctx: ToolContext, args: QuestArgs) -> list[EvidenceCard]:
        """Saved guides only: a tool call must not wait on the wiki."""
        guide = self._service.cached_guide(args.quest)
        if guide is None:
            found = self._service.search(ctx.account, args.quest, limit=1)
            guide = self._service.cached_guide(found[0].page) if found else None
        return [quest_card(self._service.prep(ctx.account, guide))] if guide else []

    async def refresh(self) -> None:
        return None

    def get_pulse_cards(self, ctx: RequestContext) -> list[PulseCard]:
        return []


def quest_card(prep: PrepReport) -> EvidenceCard:
    facts = [f"Start: {prep.start}", f"Difficulty: {prep.difficulty}, length: {prep.length}"]
    facts += [f"Requirement ({check.status}): {check.label}" for check in prep.requirements]
    facts += [f"Item: {item.text}" for item in prep.items]
    facts += [f"Fight: {kill}" for kill in prep.kills]
    return EvidenceCard(
        kind="quest",
        title=f"Quest: {prep.quest_page}",
        subject=prep.quest_page,
        facts=facts,
        url=prep.url,
    )
