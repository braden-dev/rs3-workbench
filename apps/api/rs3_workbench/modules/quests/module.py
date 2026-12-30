"""Quest runs from the wiki's quick guides."""

import sqlite3
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints

from rs3_workbench.adapters.quest_order import OPTIMAL_ORDER_PAGE
from rs3_workbench.adapters.wiki_html import clip
from rs3_workbench.adapters.wiki_pages import QuickGuide, wiki_url
from rs3_workbench.api.deps import AccountDep
from rs3_workbench.core.accounts import AccountContext
from rs3_workbench.core.requirements import Requirement, Status
from rs3_workbench.core.runs import (
    PreviewApproval,
    ReconcileReport,
    Run,
    finish_in,
)
from rs3_workbench.core.skills import canonical_skill
from rs3_workbench.db.knowledge import quest_key
from rs3_workbench.errors import ValidationFailedError
from rs3_workbench.llm.schemas import ProposalType
from rs3_workbench.llm.tool_registry import (
    AppliedAction,
    EvidenceCard,
    Tool,
    ToolArgs,
    ToolContext,
    ToolRegistry,
)
from rs3_workbench.modules.base import PulseCard, RequestContext
from rs3_workbench.modules.quests.catalogue import QuestPath, QuestSummary, QuestType, Sort
from rs3_workbench.modules.quests.service import (
    CAN_START,
    CANNOT_START,
    MAX_CANDIDATES,
    LaunchRequest,
    PrepReport,
    QuestHub,
    QuestService,
    start_anew_in,
)
from rs3_workbench.modules.quests.xp import QuestXp, XpAmount, XpQuests

# Quests that leave the choice of skill to the player: only the first few, as they fit any skill.
BY_CHOICE_SHOWN = 3
MAX_NOTE_CHARS = 160

QuestName = Annotated[str, Query(min_length=1, max_length=150)]


class RefreshRequest(BaseModel):
    expected_version: int
    # Copied from the report being confirmed. Without it, nothing that loses a tick is written.
    approval: PreviewApproval | None = None


class QuestArgs(ToolArgs):
    quest: Annotated[str, StringConstraints(strip_whitespace=True)] = Field(
        min_length=1, max_length=150
    )


class NextQuestsArgs(ToolArgs):
    limit: int = Field(5, ge=1, le=15, description="How many quests to list")


class QuestXpArgs(ToolArgs):
    skill: str = Field(min_length=1, max_length=40, description="A skill, such as Farming")
    include_completed: bool = Field(False, description="Also list the quests already finished")
    limit: int = Field(12, ge=1, le=30, description="How many quests to list")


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
            ctx: AccountDep,
            q: Annotated[str, Query(max_length=100)] = "",
            sort: Sort = "optimal",
            order: Literal["asc", "desc"] = "asc",
            eligible_only: bool = False,
            hide_completed: bool = False,
            members: Literal["all", "f2p", "members"] = "all",
            quest_type: Literal["all"] | QuestType = "all",
            limit: Annotated[int | None, Query(ge=1)] = None,
        ) -> list[QuestSummary]:
            """The whole catalogue unless told otherwise, so that a client can filter it itself."""
            return service.search(
                ctx,
                q,
                sort=sort,
                order=order,
                eligible_only=eligible_only,
                hide_completed=hide_completed,
                members=members,
                quest_type=quest_type,
                limit=limit,
            )

        # Wiki titles contain slashes and apostrophes, so they travel as query parameters.
        @router.get("/quests/guide")
        async def guide(quest: QuestName) -> QuickGuide:
            return await service.guide(quest)

        @router.get("/quests/prep")
        async def prep(ctx: AccountDep, quest: QuestName) -> PrepReport:
            return service.prep(ctx, await service.guide(quest))

        @router.post(
            "/quests/launch",
            status_code=201,
            response_model=Run,
            responses={
                200: {"model": QuestHub | Run, "description": "Multipart hub or existing checklist"}
            },
        )
        async def launch(ctx: AccountDep, request: LaunchRequest) -> Run | JSONResponse:
            result = await service.launch(ctx, request)
            if isinstance(result, QuestHub):
                return JSONResponse(result.model_dump(mode="json"))
            run, created = result
            return run if created else JSONResponse(run.model_dump(mode="json"))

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
                "Whether this character has completed, started or can start a quest, and what it "
                "needs (remaining prerequisite chain, skills from saved guides, items, fights). "
                "Also for checking access to a place that a quest "
                "unlocks.",
                QuestArgs,
                self.lookup_quest,
                progress="Checking what {quest} needs",
            )
        )
        registry.add_tool(
            Tool(
                "suggest_next_quests",
                "What to do next: quests this character has started or can start now, in the"
                " wiki's optimal order.",
                NextQuestsArgs,
                self.suggest_next,
                progress="Going through your quests",
            )
        )
        registry.add_tool(
            Tool(
                "get_quest_xp_rewards",
                "Quests that give experience in a skill: how much, and whether this character can "
                "start them now or what is missing. For training a skill with quests.",
                QuestXpArgs,
                self.quest_xp,
                progress="Looking for quests that give {skill} XP",
            )
        )
        registry.add_proposal(LaunchQuestProposal(self._service))

    def lookup_quest(self, ctx: ToolContext, args: QuestArgs) -> list[EvidenceCard]:
        """From what is saved, as a tool call must not wait on the wiki. Without a guide there
        is still the catalogue, with how far the character is."""
        service, account = self._service, ctx.account
        pages = service.find_pages(account, args.quest)
        if not pages:
            return []
        if len(pages) > 1:
            return [_which_quest_card(pages)]
        guide = service.cached_guide(pages[0])
        path = service.quest_path(account, guide.quest_page if guide else pages[0])
        if guide:
            card = quest_card(account, service.prep(account, guide), path.target if path else None)
            if (
                ctx.quest_page
                and guide.steps
                and ctx.quest_page.casefold() == guide.quest_page.casefold()
            ):
                card.facts.append(f"First step: {guide.steps[0].title}")
        elif path:
            card = catalogue_card(account, path.target, path.direct)
        else:
            return []
        if path and path.remaining:
            card.facts.extend(_path_facts(account, path))
        return [card]

    def suggest_next(self, ctx: ToolContext, args: NextQuestsArgs) -> list[EvidenceCard]:
        quests = self._service.search(ctx.account, hide_completed=True)
        return [next_quests_card(ctx.account, quests, args.limit)] if quests else []

    def quest_xp(self, ctx: ToolContext, args: QuestXpArgs) -> list[EvidenceCard]:
        skill = canonical_skill(args.skill)
        if skill is None:
            raise ValidationFailedError(f"{args.skill!r} isn't a skill. Use a name such as Farming")
        found = self._service.xp_rewards(
            ctx.account, skill, include_completed=args.include_completed
        )
        return [quest_xp_card(ctx.account, skill, found, args.limit)]

    async def refresh(self) -> None:
        return None

    def get_pulse_cards(self, ctx: RequestContext) -> list[PulseCard]:
        return []


class LaunchQuestProposal:
    proposal_type: ProposalType = "launch_quest"
    description = "Track a quest in My quests. Other checklists stay open."
    payload = QuestArgs

    def __init__(self, service: QuestService) -> None:
        self._service = service

    def prepare(self, ctx: ToolContext, payload: QuestArgs) -> tuple[str, None]:
        guide = self._service.saved_guide(ctx.account, payload.quest)
        payload.quest = guide.quest_page
        if self._service.has_open_run(ctx.account, guide.quest_page):
            raise ValidationFailedError(f"{guide.quest_page} is already in My quests")
        return f"Track {guide.quest_page}", None

    def apply(
        self,
        conn: sqlite3.Connection,
        account: AccountContext,
        payload: QuestArgs,
        expected_version: int | None,
        now: str,
    ) -> AppliedAction:
        guide = self._service.saved_guide(account, payload.quest)
        # It may have been started by hand since this was suggested.
        run = start_anew_in(conn, account, guide, now)
        return AppliedAction(
            message=f"Tracking {run.title}",
            run_id=run.id,
            undo={"run_id": run.id},
            post_apply_version=run.version,
        )

    def undo(
        self,
        conn: sqlite3.Connection,
        account: AccountContext,
        undo: dict[str, Any],
        post_apply_version: int,
        now: str,
    ) -> AppliedAction:
        run = finish_in(conn, account, undo["run_id"], post_apply_version, "archived", now)
        return AppliedAction(message=f"Stopped tracking {run.title}")


def next_quests_card(
    account: AccountContext, unfinished: list[QuestSummary], limit: int
) -> EvidenceCard:
    """The first of these, which are in optimal order, that nothing is known to prevent."""
    is_synced = account.account.quests is not None
    started = [q for q in unfinished if q.progress == "STARTED"]
    # Before a sync nobody knows what is ready. Then these are only the first in line.
    ready = [
        q
        for q in unfinished
        if q.progress != "STARTED" and (q.eligible or (not is_synced and q.eligible is None))
    ]
    # What can go on comes first. The rest is only worth mentioning along with what stops it.
    started.sort(key=lambda quest: bool(quest.locked_reasons))
    facts = [_describe_started(quest) for quest in started[:limit]]
    label = "Can be started now" if is_synced else "First in the order"
    facts += [f"{label}: {_describe(quest)}" for quest in ready[:limit]]
    if not is_synced:
        facts.append("This character isn't synced: some of these may be finished or locked")
    elif not ready:
        facts.append("No other quest is known to be ready to start")
    if not any(quest.optimal_rank for quest in unfinished):
        facts.append("The wiki's optimal order isn't saved yet, so these are in no special order")
    elif account.policy.is_ironman:
        facts.append("The order doesn't take into account what ironman accounts can't buy or trade")
    return EvidenceCard(
        kind="quest",
        title="Next quests in the optimal order",
        facts=facts,
        url=wiki_url(OPTIMAL_ORDER_PAGE),
    )


def _describe_started(quest: QuestSummary) -> str:
    if not quest.locked_reasons:
        return f"Already started: {_describe(quest)}"
    return f"Already started, but blocked ({', '.join(quest.locked_reasons)}): {_describe(quest)}"


def _describe(quest: QuestSummary) -> str:
    points = f"{quest.qp} quest point{'' if quest.qp == 1 else 's'}" if quest.qp else None
    rank = f"step {quest.optimal_rank}" if quest.optimal_rank else None
    details = ", ".join(filter(None, (rank, quest.difficulty, quest.length, points)))
    return f"{quest.name} ({details})" if details else quest.name


def quest_xp_card(account: AccountContext, skill: str, found: XpQuests, limit: int) -> EvidenceCard:
    level = account.account.skill_level(skill)
    facts = [f"This character has {level} {skill}"] if level is not None else []
    facts += [_describe_xp(one, skill) for one in found.direct[:limit]]
    if len(found.direct) > limit:
        facts.append(f"There are more quests with {skill} XP than are listed here")
    facts += [
        f"Any skill, so {skill} too: {_describe_xp(one, skill)}"
        for one in found.by_choice[:BY_CHOICE_SHOWN]
    ]
    if found.is_missing:
        facts.append(
            "Quest rewards aren't downloaded yet, so this list isn't complete. The player can get "
            "them with Sync Wiki Data, in Settings under Wiki data"
        )
    elif not found.direct and found.by_choice:
        facts.append(
            f"No direct fixed {skill} XP rewards are known in the quests that this character has"
            " left, only those above, where the player chooses the skill"
        )
    elif not found.direct:
        facts.append(f"No quest that this character has left is known to give {skill} XP")
    if account.account.quests is None:
        facts.append("This character isn't synced: some of these may be finished or locked")
    return EvidenceCard(
        kind="quest",
        title=f"Quests that give {skill} XP",
        facts=facts,
        url=wiki_url("Quest experience rewards"),
    )


def _describe_xp(one: QuestXp, skill: str) -> str:
    quest = one.quest
    part = f" (part of {quest.subquest_of})" if quest.subquest_of else ""
    given = " + ".join(_describe_amount(amount, skill) for amount in one.amounts)
    return f"{quest.name}{part}: {given}; {_describe_readiness(quest)}"


def _describe_amount(amount: XpAmount, skill: str) -> str:
    # The lamp in brackets, or it would be the lamps that this counts.
    figure = f"{amount.xp:,.0f}" if amount.xp.is_integer() else f"{amount.xp:,}"
    lamp = "lamp" if amount.is_lamp else None
    if amount.skill == skill:
        return f"{figure} {skill} XP" + (f" ({lamp})" if lamp else "")
    # What it may be used on, and from which level.
    about = "; ".join(filter(None, (lamp, f"wiki: {clip(amount.note, MAX_NOTE_CHARS)}")))
    return f"{figure} XP ({about})"


def _describe_readiness(quest: QuestSummary) -> str:
    if quest.progress == "COMPLETED":
        return "already completed"
    if quest.locked_reasons:
        started = "started, but blocked" if quest.progress == "STARTED" else "can't start yet"
        return f"{started}: {', '.join(quest.locked_reasons)}"
    if quest.progress == "STARTED":
        return "already started, can go on now"
    return "can start now" if quest.eligible else "unconfirmed whether it can be started"


def _which_quest_card(pages: list[str]) -> EvidenceCard:
    more = ["There are others. Ask for more of the name"] if len(pages) > MAX_CANDIDATES else []
    return EvidenceCard(
        kind="search",
        title="Which quest?",
        facts=[
            "Several quests have that in their name. Ask again with the whole name of one",
            *pages[:MAX_CANDIDATES],
            *more,
        ],
    )


def _requirement_label(account: AccountContext, check: Requirement) -> str:
    level = account.account.skill_level(check.skill) if check.skill else None
    if level is None:
        return check.label
    return f"{check.label} (this character has {level} {check.skill})"


def _path_facts(account: AccountContext, path: QuestPath) -> list[str]:
    direct = {quest_key(check.quest) for check in path.direct if check.quest}
    facts = []
    if any(quest_key(q.page) not in direct for q in path.remaining):
        chain = []
        for quest in path.remaining:
            if quest.progress == "STARTED":
                status = "in progress"
            elif quest.eligible is not None:
                status = "ready" if quest.eligible else "locked"
            else:
                status = "unknown"
            partial = ", partial completion" if quest_key(quest.page) in path.partial else ""
            chain.append(f"{quest.page} ({status}{partial})")
        facts.append("Remaining prerequisite quest chain: " + " → ".join(chain))
    for check in path.skills.values():
        if check.quest != path.target.page and check.status is not Status.MET:
            label = _requirement_label(account, check)
            facts.append(f"Prerequisite skill ({check.status}) for {check.quest}: {label}")
    return facts


def quest_card(
    account: AccountContext, prep: PrepReport, quest: QuestSummary | None
) -> EvidenceCard:
    facts = [_describe_progress(account, quest)]
    facts += [f"Start: {prep.start}", f"Difficulty: {prep.difficulty}, length: {prep.length}"]
    is_done = quest is not None and quest.progress == "COMPLETED"
    for check in prep.requirements:
        if is_done and check.label in (CAN_START, CANNOT_START):
            continue
        facts.append(f"Requirement ({check.status}): {_requirement_label(account, check)}")
    facts += [f"Item: {item.text}" for item in prep.items]
    facts += [f"Fight: {kill}" for kill in prep.kills]
    facts += [f"Subquest, with a guide of its own: {part.page}" for part in prep.subquests]
    return EvidenceCard(
        kind="quest",
        title=f"Quest: {prep.quest_page}",
        subject=prep.quest_page,
        facts=facts,
        url=prep.url,
    )


def catalogue_card(
    account: AccountContext, quest: QuestSummary, checks: list[Requirement]
) -> EvidenceCard:
    """For a quest whose guide isn't saved: how far the character is, and what is known of it."""
    facts = [_describe_progress(account, quest)]
    if quest.progress != "COMPLETED":
        if quest.eligibility_source == "jagex" and quest.progress == "NOT_STARTED":
            facts.append(CAN_START if quest.eligible else CANNOT_START)
        else:
            facts += [f"In the way: {reason}" for reason in quest.locked_reasons]
    facts.extend(f"Requirement ({check.status}): {check.label}" for check in checks)
    about = {True: "Members only", False: "Free-to-play players can do it", None: None}
    points = f"{quest.qp} quest point{'' if quest.qp == 1 else 's'}" if quest.qp else None
    facts += filter(None, (about[quest.is_members], points))
    for label, value in (
        ("Difficulty", quest.difficulty),
        ("Length", quest.length),
        ("Series", quest.series),
        ("Start area", quest.start_area),
    ):
        if value:
            facts.append(f"{label}: {value}")
    facts.append(
        "The full guide and item list are not saved here. "
        "They are in the section Overview of its wiki page"
    )
    return EvidenceCard(
        kind="quest",
        title=f"Quest: {quest.name}",
        subject=quest.page,
        facts=facts,
        url=wiki_url(quest.page),
    )


def _describe_progress(account: AccountContext, quest: QuestSummary | None) -> str:
    if account.account.quests is None:
        return "Quest status: unknown, as this character was never synced"
    match quest.progress if quest else None:
        case "COMPLETED":
            return "Quest status: Completed"
        case "STARTED":
            return "Quest status: In progress"
        case "NOT_STARTED":
            return "Quest status: Not started"
        case _:
            return "Quest status: unknown, as it isn't on this character's quest list"
