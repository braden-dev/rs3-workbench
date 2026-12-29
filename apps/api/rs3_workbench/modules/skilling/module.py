"""Account-scoped, read-only skill planning from local knowledge."""

from fastapi import APIRouter

from rs3_workbench.api.deps import AccountDep
from rs3_workbench.clock import Clock
from rs3_workbench.core.policy import AccountMode
from rs3_workbench.core.skills import ELITE_SKILLS, FREE_SKILLS, SKILLS, canonical_skill
from rs3_workbench.core.travel import TravelResolver
from rs3_workbench.core.view import View
from rs3_workbench.curated import SkillingUnlock
from rs3_workbench.db.connection import Database
from rs3_workbench.errors import NotFoundError
from rs3_workbench.llm.tool_registry import ToolRegistry
from rs3_workbench.modules.base import PulseCard, RequestContext
from rs3_workbench.modules.quests.catalogue import load_catalogue
from rs3_workbench.modules.skilling.methods import TrainingMethods, methods
from rs3_workbench.modules.skilling.progress import (
    Guide,
    Milestone,
    SkillRewards,
    guides,
    milestones,
    rewards,
)


class SkillSummary(View):
    skill: str
    level: int | None
    is_members_skill: bool
    is_elite: bool
    is_lowest: bool
    ready_quest_xp_count: int
    ready_quest_xp_total: int
    close_unlocks_count: int
    primary_guide: Guide


class SkillingOverview(View):
    total_level: int
    is_synced: bool
    account_mode: AccountMode
    is_members: bool
    lowest_skills: list[str]
    skills: list[SkillSummary]


class SkillDetail(View):
    skill: str
    level: int | None
    guides: list[Guide]
    key_unlocks: list[Milestone]
    quest_xp: SkillRewards
    methods: TrainingMethods


class SkillingModule:
    module_id = "skilling"
    display_name = "Skilling"
    description = "Training guides, quest XP, milestones and spots for this character."

    def __init__(
        self,
        knowledge: Database,
        travel: TravelResolver,
        clock: Clock,
        unlocks: list[SkillingUnlock],
    ) -> None:
        self.knowledge = knowledge
        self.travel = travel
        self.clock = clock
        self.unlocks = unlocks

    def register_routes(self, router: APIRouter) -> None:
        @router.get("/skilling/overview")
        def skilling_overview(ctx: AccountDep) -> SkillingOverview:
            levels = {s: level for s in SKILLS if (level := ctx.account.skill_level(s)) is not None}
            minimum = min(levels.values(), default=None)
            lowest = [s for s, level in levels.items() if level == minimum]
            summaries = []
            with self.knowledge.read() as conn:
                catalogue = load_catalogue(conn, ctx)
                for skill in SKILLS:
                    ready = rewards(conn, catalogue, skill, direct_only=True).ready_now
                    unlocks = milestones(skill, ctx, self.unlocks)
                    summaries.append(
                        SkillSummary(
                            skill=skill,
                            level=levels.get(skill),
                            is_members_skill=skill not in FREE_SKILLS,
                            is_elite=skill in ELITE_SKILLS,
                            is_lowest=skill in lowest,
                            ready_quest_xp_count=len(ready),
                            ready_quest_xp_total=int(sum(row.xp for row in ready)),
                            close_unlocks_count=sum(u.status == "close" for u in unlocks),
                            primary_guide=guides(skill, ctx)[0],
                        )
                    )
            return SkillingOverview(
                total_level=sum(levels.values()),
                is_synced=bool(levels),
                account_mode=ctx.account.account_mode,
                is_members=ctx.account.is_members,
                lowest_skills=lowest,
                skills=summaries,
            )

        @router.get("/skilling/{skill}")
        def skill_detail(skill: str, ctx: AccountDep) -> SkillDetail:
            name = canonical_skill(skill)
            if not name:
                raise NotFoundError("Unknown skill")
            with self.knowledge.read() as conn:
                return SkillDetail(
                    skill=name,
                    level=ctx.account.skill_level(name),
                    guides=guides(name, ctx),
                    key_unlocks=milestones(name, ctx, self.unlocks),
                    quest_xp=rewards(conn, load_catalogue(conn, ctx), name),
                    methods=methods(conn, ctx, name, self.travel, self.clock),
                )

    def register_tools(self, registry: ToolRegistry) -> None:
        pass

    async def refresh(self) -> None:
        pass

    def get_pulse_cards(self, ctx: RequestContext) -> list[PulseCard]:
        return []
