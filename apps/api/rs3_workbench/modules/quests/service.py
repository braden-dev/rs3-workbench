"""Quest guides turned into runs, and what a character still needs before starting."""

import sqlite3
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from rs3_workbench.adapters.wiki_pages import (
    GuideSection,
    QuestRequirements,
    QuickGuide,
    SubquestLink,
    wiki_url,
)
from rs3_workbench.core import requirements as req
from rs3_workbench.core.accounts import AccountContext
from rs3_workbench.core.requirements import Requirement, Status
from rs3_workbench.core.runs import (
    PreviewApproval,
    ReconcileReport,
    Run,
    RunDraft,
    RunEngine,
    find_open_in,
    start_in,
)
from rs3_workbench.core.steps import ItemNeed
from rs3_workbench.db.connection import Database
from rs3_workbench.db.guides import load_guide, removed_title
from rs3_workbench.db.knowledge import is_removed_quest, normalise_name
from rs3_workbench.errors import (
    InvalidStateError,
    NotFoundError,
    UpstreamError,
    ValidationFailedError,
)
from rs3_workbench.modules.quests.catalogue import (
    QuestSummary,
    QuestType,
    Sort,
    load_catalogue,
    sort_quests,
)
from rs3_workbench.modules.quests.eligibility import skill_checks
from rs3_workbench.sync.incremental import WikiSync

MODULE_ID = "quests"
STATE_VERSION = 1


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
    # Of a quest without steps of its own, which are what can be started instead.
    subquests: list[SubquestLink] = Field(default_factory=list)


class QuestHub(BaseModel):
    """What there is instead of a run for a quest that is only the sum of its subquests."""

    quest_page: str
    url: str
    subquests: list[SubquestLink]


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

    def search(
        self,
        ctx: AccountContext,
        query: str = "",
        *,
        sort: Sort = "optimal",
        order: Literal["asc", "desc"] = "asc",
        eligible_only: bool = False,
        hide_completed: bool = False,
        members: Literal["all", "f2p", "members"] = "all",
        quest_type: Literal["all"] | QuestType = "all",
        limit: int | None = None,
    ) -> list[QuestSummary]:
        """Quests whose name, series or starting area has the query in it.

        ``eligible_only`` is for what can be played now, so it leaves out finished quests, and
        everything that an unsynced character may or may not be able to do.
        """
        wanted = normalise_name(query)

        def is_wanted(quest: QuestSummary) -> bool:
            texts = (quest.name, quest.series, quest.start_area)
            return (
                any(wanted in normalise_name(text) for text in texts if text)
                and not (eligible_only and (quest.progress == "COMPLETED" or not quest.eligible))
                and not (hide_completed and quest.progress == "COMPLETED")
                and (members == "all" or quest.is_members is (members == "members"))
                and quest_type in ("all", quest.quest_type)
            )

        found = [quest for quest in self._catalogue(ctx) if is_wanted(quest)]
        return sort_quests(found, sort, is_descending=order == "desc")[:limit]

    def find(self, ctx: AccountContext, name: str, *, limit: int) -> list[QuestSummary]:
        """Quests with this in their name, the closest first."""
        wanted = normalise_name(name)

        def distance(quest: QuestSummary) -> tuple[bool, bool, bool, bool]:
            key = normalise_name(quest.name)
            return (
                key != wanted,
                not key.startswith(wanted),
                quest.progress == "COMPLETED",
                not quest.has_guide,
            )

        found = [q for q in self._catalogue(ctx) if wanted in normalise_name(q.name)]
        return sorted(sort_quests(found, "name"), key=distance)[:limit]

    def _catalogue(self, ctx: AccountContext) -> list[QuestSummary]:
        with self._db.read() as conn:
            return load_catalogue(conn, ctx)

    def cached_guide(self, quest: str) -> QuickGuide | None:
        """Not for a quest that can't be played any more, though its guide may still be saved."""
        with self._db.read() as conn:
            found = None if is_removed_quest(conn, quest) else load_guide(conn, quest)
            if found is None or removed_title(conn, found[0].titles):
                return None
            return _without_removed(conn, found[0])

    def find_saved_guide(self, ctx: AccountContext, name: str) -> QuickGuide | None:
        """Also for a name that isn't quite right."""
        if guide := self.cached_guide(name):
            return guide
        found = self.find(ctx, name, limit=1)
        return self.cached_guide(found[0].page) if found else None

    def saved_guide(self, ctx: AccountContext, name: str) -> QuickGuide:
        """One that a run can be made of right away, without asking the wiki."""
        guide = self.find_saved_guide(ctx, name)
        if guide is None:
            raise NotFoundError(f"There is no saved guide for {name}. Open it under Quests first")
        if not guide.is_usable:
            parts = ", ".join(part.page for part in guide.subquests)
            raise ValidationFailedError(
                f"{guide.quest_page} has no steps of its own. Start one of its parts: {parts}"
                if parts
                else f"Nothing of {guide.quest_page} is left in the game"
            )
        return guide

    def has_open_run(self, ctx: AccountContext, quest_page: str) -> bool:
        return self._runs.find_open(ctx, MODULE_ID, quest_page) is not None

    async def guide(self, quest: str) -> QuickGuide:
        """The cached guide, or a live copy the first time a quest is opened.

        ``NotFoundError`` for quests that were removed from the game.
        """
        if cached := self.cached_guide(quest):
            return cached
        try:
            guide = await self._sync.fetch_guide(quest)
        except UpstreamError as exc:
            self._refuse_saved(quest)
            raise UpstreamError(
                f"The guide for {quest} isn't saved yet and the wiki can't be reached",
                cause=exc.message,
            ) from exc
        with self._db.read() as conn:
            return _without_removed(conn, guide)

    def _refuse_saved(self, quest: str) -> None:
        """Says what is wrong with a saved guide that can't be used, if there is one."""
        with self._db.read() as conn:
            found = load_guide(conn, quest)
            if found and (title := removed_title(conn, found[0].titles)):
                raise NotFoundError(f"{title} was removed from the game")

    # -- preparing

    def prep(self, ctx: AccountContext, guide: QuickGuide) -> PrepReport:
        report = _compile_prep(ctx, _state_of(guide), guide.source_revid, done=set())
        report.subquests = guide.subquests
        return report

    def prep_for_run(self, ctx: AccountContext, run_id: str) -> PrepReport:
        """From the run's own snapshot, leaving out nothing but marking finished sections."""
        run = self._quest_run(ctx, run_id)
        unfinished = {step.section for step in run.steps if not step.checked}
        done = {step.section for step in run.steps} - unfinished
        state = QuestRunState.model_validate(run.state)
        return _compile_prep(ctx, state, run.source_revid, done)

    # -- running

    async def launch(self, ctx: AccountContext, request: LaunchRequest) -> Run | QuestHub:
        """A run, or the subquests to choose from if the quest has nothing else to follow."""
        guide = await self.guide(request.quest)
        if not guide.is_usable:
            if not guide.subquests:
                raise NotFoundError(f"Nothing of {guide.quest_page} is left in the game")
            url = wiki_url(guide.quest_page)
            return QuestHub(quest_page=guide.quest_page, url=url, subquests=guide.subquests)
        draft = draft_of(guide)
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
        if not guide.is_usable:
            raise NotFoundError(f"The quick guide for {guide.quest_page} has no checklist any more")
        return self._runs.reconcile(ctx, run_id, draft_of(guide), expected_version, approval)

    def _quest_run(self, ctx: AccountContext, run_id: str) -> Run:
        return _require_quest(self._runs.get(ctx, run_id))


def _without_removed(conn: sqlite3.Connection, guide: QuickGuide) -> QuickGuide:
    """Subquests can't be started either once they are gone from the game."""
    playable = [quest for quest in guide.subquests if not is_removed_quest(conn, quest.page)]
    return guide.model_copy(update={"subquests": playable})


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


def start_anew_in(
    conn: sqlite3.Connection, ctx: AccountContext, guide: QuickGuide, now: str
) -> tuple[Run, str | None]:
    """Like ``start_in``, but only if the character has no open run of this quest."""
    if run_id := find_open_in(conn, ctx, MODULE_ID, guide.quest_page):
        raise InvalidStateError(
            f"You have already started {guide.quest_page}. It is among your runs", run_id=run_id
        )
    return start_in(conn, ctx, draft_of(guide), now)


def draft_of(guide: QuickGuide) -> RunDraft:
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

    skills, notes = skill_checks(ctx, needs)
    checks += skills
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
