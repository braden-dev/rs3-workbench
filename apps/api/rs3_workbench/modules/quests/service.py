"""Quest guides turned into runs, and what a character still needs before starting."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from rs3_workbench.adapters.wiki_pages import GuideSection, QuestRequirements, QuickGuide, wiki_url
from rs3_workbench.core import requirements as req
from rs3_workbench.core.accounts import AccountContext
from rs3_workbench.core.requirements import Requirement, Status
from rs3_workbench.core.runs import PreviewApproval, ReconcileReport, Run, RunDraft, RunEngine
from rs3_workbench.core.steps import ItemNeed
from rs3_workbench.db.connection import Database
from rs3_workbench.db.guides import load_guide
from rs3_workbench.db.knowledge import normalise_name
from rs3_workbench.errors import UpstreamError, ValidationFailedError
from rs3_workbench.sync.incremental import WikiSync

MODULE_ID = "quests"
STATE_VERSION = 1
_IRONMAN_PREFIX = "Ironman: "


class QuestSummary(BaseModel):
    name: str
    page: str
    difficulty: str | None = None
    is_members: bool | None = None
    has_guide: bool = False
    # None until the character has been synced.
    progress: Literal["COMPLETED", "STARTED", "NOT_STARTED"] | None = None
    eligible: bool | None = None


class QuestRunState(BaseModel):
    """Snapshotted into the run, so preparation keeps working without ``knowledge.db``."""

    quest_page: str
    guide_title: str
    requirements: QuestRequirements
    sections: list[GuideSection]


class PrepSection(BaseModel):
    title: str
    items: list[ItemNeed]
    recommended: list[ItemNeed]
    # Only for a run: every step of the section is ticked.
    is_done: bool = False


class PrepReport(BaseModel):
    quest_page: str
    url: str
    guide_title: str
    source_revid: int | None = None
    start: str
    difficulty: str
    length: str
    status: Status
    requirements: list[Requirement]
    items: list[ItemNeed]
    sections: list[PrepSection]
    recommended: list[str]
    kills: list[str]
    warn_combat: bool = False


class LaunchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quest: str = Field(min_length=1, max_length=150)
    # Set both to launch the quest as a detour from a run in progress.
    parent_run_id: str | None = None
    expected_version: int | None = None


class QuestService:
    def __init__(self, knowledge: Database, sync: WikiSync, runs: RunEngine) -> None:
        self._db = knowledge
        self._sync = sync
        self._runs = runs

    # -- finding

    def search(self, ctx: AccountContext, query: str, limit: int = 30) -> list[QuestSummary]:
        """Quests from the wiki catalogue and the character's own quest list.

        The latter lives in ``workspace.db``, so this still answers with an empty catalogue.
        """
        wanted = normalise_name(query)
        with self._db.read() as conn:
            guides = {
                row["quest_page"]
                for row in conn.execute("SELECT quest_page FROM quest_quick_guides")
            }
            found = {
                normalise_name(row["name"]): QuestSummary(
                    name=row["name"],
                    page=row["page_name"],
                    difficulty=row["official_difficulty"],
                    is_members=row["is_members_only"],
                )
                for row in conn.execute("SELECT * FROM quests")
            }
        for title in guides:
            found.setdefault(normalise_name(title), QuestSummary(name=title, page=title))
        for progress in (ctx.account.quests or {}).values():
            summary = found.setdefault(
                normalise_name(progress.title),
                QuestSummary(name=progress.title, page=progress.title),
            )
            summary.progress, summary.eligible = progress.status, progress.eligible
        matches = [quest for key, quest in found.items() if wanted in key]
        for quest in matches:
            quest.has_guide = quest.page in guides
        matches.sort(
            key=lambda q: (
                not normalise_name(q.name).startswith(wanted),
                q.progress == "COMPLETED",
                not q.has_guide,
                q.name.casefold(),
            )
        )
        return matches[:limit]

    def cached_guide(self, quest: str) -> QuickGuide | None:
        with self._db.read() as conn:
            found = load_guide(conn, quest)
        return found[0] if found else None

    async def guide(self, quest: str) -> QuickGuide:
        """The cached guide, or a live copy the first time a quest is opened."""
        if cached := self.cached_guide(quest):
            return cached
        try:
            return await self._sync.fetch_guide(quest)
        except UpstreamError as exc:
            raise UpstreamError(
                f"The guide for {quest} isn't saved yet and the wiki can't be reached",
                cause=exc.message,
            ) from exc

    # -- preparing

    def prep(self, ctx: AccountContext, guide: QuickGuide) -> PrepReport:
        return _compile_prep(ctx, _state_of(guide), guide.source_revid, done=set())

    def prep_for_run(self, ctx: AccountContext, run_id: str) -> PrepReport:
        """From the run's own snapshot, leaving out nothing but marking finished sections."""
        run = self._quest_run(ctx, run_id)
        unfinished = {step.section for step in run.steps if not step.checked}
        done = {step.section for step in run.steps} - unfinished
        state = QuestRunState.model_validate(run.state)
        return _compile_prep(ctx, state, run.source_revid, done)

    # -- running

    async def launch(self, ctx: AccountContext, request: LaunchRequest) -> Run:
        draft = _draft(await self.guide(request.quest))
        if request.parent_run_id is None:
            return self._runs.start(ctx, draft)
        if request.expected_version is None:
            raise ValidationFailedError("Launching as a detour needs the parent's version")
        return self._runs.push_detour(ctx, request.parent_run_id, draft, request.expected_version)

    async def refresh_run(
        self,
        ctx: AccountContext,
        run_id: str,
        expected_version: int,
        approval: PreviewApproval | None,
    ) -> ReconcileReport:
        """Fetch the guide again and line the run up with it.

        The wiki may change between a preview and its approval, so the fresh copy has to lead to
        the very same result that was approved.
        """
        run = self._runs.require_editable(ctx, run_id, expected_version)
        state = QuestRunState.model_validate(_require_quest(run).state)
        guide = await self._sync.fetch_guide(state.quest_page)
        return self._runs.reconcile(ctx, run_id, _draft(guide), expected_version, approval)

    def _quest_run(self, ctx: AccountContext, run_id: str) -> Run:
        return _require_quest(self._runs.get(ctx, run_id))


def _require_quest(run: Run) -> Run:
    if run.module_id != MODULE_ID:
        raise ValidationFailedError("That run is not a quest")
    return run


def _state_of(guide: QuickGuide) -> QuestRunState:
    return QuestRunState(
        quest_page=guide.quest_page,
        guide_title=guide.guide_title,
        requirements=guide.requirements,
        sections=guide.sections,
    )


def _draft(guide: QuickGuide) -> RunDraft:
    state: dict[str, Any] = _state_of(guide).model_dump(mode="json")
    return RunDraft(
        module_id=MODULE_ID,
        module_state_version=STATE_VERSION,
        title=guide.quest_page,
        target_entity=guide.quest_page,
        source_page_id=guide.source_page_id,
        source_revid=guide.source_revid,
        parser_version=guide.parser_version,
        state=state,
        steps=guide.steps,
    )


def _compile_prep(
    ctx: AccountContext, state: QuestRunState, revid: int | None, done: set[str]
) -> PrepReport:
    needs = state.requirements
    checks = _requirements(ctx, state)
    return PrepReport(
        quest_page=state.quest_page,
        url=wiki_url(state.quest_page),
        guide_title=state.guide_title,
        source_revid=revid,
        start=needs.start,
        difficulty=needs.difficulty,
        length=needs.length,
        status=req.worst(check.status for check in checks),
        requirements=checks,
        items=needs.items,
        sections=[
            PrepSection(**section.model_dump(), is_done=section.title in done)
            for section in state.sections
        ],
        recommended=needs.recommended,
        kills=needs.kills,
        warn_combat=ctx.policy.warn_dangerous and bool(needs.kills),
    )


def _requirements(ctx: AccountContext, state: QuestRunState) -> list[Requirement]:
    account, needs = ctx.account, state.requirements
    checks: list[Requirement] = []
    if gate := req.membership(needs.is_members, account):
        checks.append(gate)
    checks += _prerequisite_quests(ctx, state.quest_page)

    notes = [n for n in needs.other if ctx.policy.is_ironman or not n.startswith(_IRONMAN_PREFIX)]
    for need in needs.skills:
        if need.ironman_only and not ctx.policy.is_ironman:
            continue
        check = req.skill(need.skill, need.level, account)
        # "38 Cooking, or …": the text after the level names other ways to qualify.
        prefix = f"{_IRONMAN_PREFIX if need.ironman_only else ''}{need.level} {need.skill}"
        if alternative := next((n for n in notes if n.startswith(prefix)), None):
            notes.remove(alternative)
            status = Status.MET if check.status is Status.MET else Status.UNKNOWN
            check = check.model_copy(update={"label": alternative, "status": status})
        checks.append(check)
    checks += [Requirement(kind="other", label=note, status=Status.UNKNOWN) for note in notes]
    return checks


def _prerequisite_quests(ctx: AccountContext, quest: str) -> list[Requirement]:
    """Jagex's own verdict, since the wiki's guides don't always list earlier quests."""
    progress = ctx.account.quest(quest)
    if progress is None or progress.eligible is None:
        label, status = "Earlier quests (sync the character to check)", Status.UNKNOWN
    elif progress.eligible or progress.status != "NOT_STARTED":
        label, status = "Jagex says this quest can be started", Status.MET
    else:
        label, status = "Jagex says this quest can't be started yet", Status.UNMET
    return [Requirement(kind="other", label=label, status=status)]
