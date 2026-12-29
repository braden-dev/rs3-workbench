"""Tools and proposals over the shared core: search, travel and runs."""

import sqlite3
from typing import Any

from pydantic import Field

from rs3_workbench.core.accounts import AccountContext
from rs3_workbench.core.entities import EntityResolver
from rs3_workbench.core.runs import (
    Run,
    RunDraft,
    RunEngine,
    StepState,
    add_pin_in,
    delete_pin_in,
    finish_in,
    get_run,
    push_detour_in,
    restore_step_in,
    set_step_checked_in,
)
from rs3_workbench.core.skills import SKILLS
from rs3_workbench.core.steps import StepDraft
from rs3_workbench.core.travel import TravelOption, TravelResolver
from rs3_workbench.errors import NotFoundError, ValidationFailedError
from rs3_workbench.llm.schemas import ProposalType
from rs3_workbench.llm.tool_registry import (
    AppliedAction,
    EvidenceCard,
    Tool,
    ToolArgs,
    ToolContext,
    ToolRegistry,
)

STEPS_AHEAD = 5
QUESTS_SHOWN = 10

_MODES = {
    "main": "Main",
    "ironman": "Ironman",
    "hardcore_ironman": "Hardcore Ironman",
    "group_ironman": "Group Ironman",
    "competitive_gim": "Competitive Group Ironman",
}


class SearchArgs(ToolArgs):
    query: str = Field(min_length=1, max_length=100)


class TravelArgs(ToolArgs):
    destination: str = Field(min_length=1, max_length=100, description="A place in Gielinor")


class NoArgs(ToolArgs):
    pass


def register_core_tools(
    registry: ToolRegistry, entities: EntityResolver, travel: TravelResolver, runs: RunEngine
) -> None:
    def search(ctx: ToolContext, args: SearchArgs) -> list[EvidenceCard]:
        found = entities.search(args.query, limit=8)
        if not found:
            return []
        facts = [f"{match.ref.name} ({match.ref.kind})" for match in found]
        return [EvidenceCard(kind="search", title=f"Search: {args.query}", facts=facts)]

    def find_travel(ctx: ToolContext, args: TravelArgs) -> list[EvidenceCard]:
        options = travel.search(args.destination, ctx.account.account, limit=5)
        return [travel_card(args.destination, options)] if options else []

    def current_run(ctx: ToolContext, args: NoArgs) -> list[EvidenceCard]:
        run = open_run(ctx, runs)
        return [run_card(run)] if run else []

    def character_profile(ctx: ToolContext, args: NoArgs) -> list[EvidenceCard]:
        return [profile_card(ctx.account)]

    registry.add_tool(
        Tool(
            "get_character_profile",
            "Read who is playing: every skill level, account type, membership, group and whom they "
            "can trade with, quest points and which quests are under way. Look here before "
            "recommending how to train or what to do.",
            NoArgs,
            character_profile,
            progress="Reading your character",
        )
    )
    registry.add_tool(
        Tool(
            "search_names",
            "Find items, quests, monsters or shops by name.",
            SearchArgs,
            search,
            progress="Searching for {query}",
        )
    )
    registry.add_tool(
        Tool(
            "find_travel",
            "List this character's teleports near a place, with whether each is unlocked.",
            TravelArgs,
            find_travel,
            progress="Finding ways to {destination}",
        )
    )
    registry.add_tool(
        Tool(
            "get_current_run",
            "Read the player's current run: the active step, what comes next, and step ids.",
            NoArgs,
            current_run,
            progress="Reading your run",
        )
    )
    registry.add_proposal(PushDetourProposal(runs))
    registry.add_proposal(AddPinProposal(runs))
    registry.add_proposal(CheckStepProposal(runs))


def open_run(ctx: ToolContext, runs: RunEngine) -> Run | None:
    """The run the player is looking at, or else their active one."""
    if ctx.run_id:
        return runs.get(ctx.account, ctx.run_id)
    active = next((r for r in runs.list_runs(ctx.account) if r.status == "active"), None)
    return runs.get(ctx.account, active.id) if active else None


def describe_character(account: AccountContext) -> str:
    membership = "Members" if account.account.is_members else "Free-to-play"
    return f"{_MODES[account.account.account_mode]}, {membership}"


def describe_trading(account: AccountContext) -> str:
    """What kind of trading this account is allowed. A group can make all the difference."""
    policy, group = account.policy, account.group
    if not policy.is_ironman:
        return "can use the Grand Exchange and trade with anyone"
    if policy.has_transfer_group and group:
        names = ", ".join(mate.rsn for mate in account.teammates)
        return (
            f"can trade with groupmates{f' ({names})' if names else ''} in the group {group.name}, "
            "but with nobody else, and cannot use the Grand Exchange (except for bonds)"
        )
    if account.account.account_mode in ("group_ironman", "competitive_gim"):
        return (
            "can trade with groupmates, but the group isn't set up here; "
            "cannot use the Grand Exchange (except for bonds) or trade with anyone else"
            + (", including the members of the clan party" if group else "")
        )
    return "cannot use the Grand Exchange (except for bonds) or trade with other players"


def describe_group(account: AccountContext) -> str | None:
    """Whom the character plays with, and whether that means that they can trade."""
    group = account.group
    if group is None:
        return None
    names = ", ".join(mate.rsn for mate in account.teammates)
    others = f" with {names}" if names else ", with nobody else in it here"
    kind = "clan party" if group.mode == "clan_party" else _MODES[group.mode]
    if account.policy.has_transfer_group:
        return f"{group.name}, a {kind} group{others}. Its members can trade items with each other"
    if not account.policy.is_ironman:
        return f"{group.name}, a {kind}{others}"
    return (
        f"{group.name}, a {kind}{others}. This is not a trading group: "
        "this character can't trade with its members"
    )


def _quests(count: int) -> str:
    return f"{count} quest{'' if count == 1 else 's'}"


def profile_card(account: AccountContext) -> EvidenceCard:
    who = account.account
    facts = [
        f"Account: {describe_character(account)}",
        f"Trading: {describe_trading(account)}",
    ]
    if together := describe_group(account):
        facts.append(f"Group: {together}")
    if who.skills is None:
        facts.append("Skills: unknown, as this character was never synced")
    else:
        levels = {name: who.skill_level(name) for name in SKILLS}
        known = {name: level for name, level in levels.items() if level is not None}
        facts.append(f"Skills: {', '.join(f'{name} {level}' for name, level in known.items())}")
        facts.append(f"Total level {sum(known.values()):,}")
    if who.quests is None:
        facts.append("Quests: unknown, as this character was never synced")
    else:
        quests = list(who.quests.values())
        by_status = {
            status: [quest.title for quest in quests if quest.status == status]
            for status in ("COMPLETED", "STARTED", "NOT_STARTED")
        }
        completed, started, untouched = (len(titles) for titles in by_status.values())
        facts.append(
            f"Quests: {_quests(completed)} completed, {_quests(started)} in progress, "
            f"{_quests(untouched)} not started"
        )
        if titles := by_status["STARTED"]:
            more = " and others" if len(titles) > QUESTS_SHOWN else ""
            facts.append(f"Quests in progress: {', '.join(titles[:QUESTS_SHOWN])}{more}")
    if who.qp is not None:
        facts.append(f"{who.qp} quest points" + (f", of {who.qp_max}" if who.qp_max else ""))
    return EvidenceCard(kind="profile", title=f"Character: {who.rsn}", facts=facts)


def travel_card(destination: str, options: list[TravelOption]) -> EvidenceCard:
    return EvidenceCard(
        kind="travel",
        title=f"Travel: {destination}",
        subject=destination,
        facts=[describe_travel(option) for option in options],
    )


def describe_travel(option: TravelOption) -> str:
    blockers = [r.label for r in option.requirements if r.status != "met"]
    suffix = f" (needs: {', '.join(blockers)})" if blockers else ""
    return f"{option.name} → {option.destination}: {option.availability}{suffix}"


def run_card(run: Run) -> EvidenceCard:
    ids = [step.id for step in run.steps]
    position = ids.index(run.active_step_id) if run.active_step_id in ids else 0
    facts = [f"{run.steps_checked} of {run.steps_total} steps done; status {run.status}"]
    for offset, step in enumerate(run.steps[position : position + STEPS_AHEAD]):
        label = "Current step" if offset == 0 else "Then"
        done = " (done)" if step.checked else ""
        facts.append(f"{label}: {step.title}{done} [step_id {step.id}]")
    facts += [f"Pinned note: {pin.text}" for pin in run.pins if not pin.resolved]
    return EvidenceCard(kind="run", title=f"Run: {run.title}", facts=facts)


# ------------------------------------------------------------------------------ proposals


class PushDetourPayload(ToolArgs):
    title: str = Field(min_length=1, max_length=200)
    steps: list[str] = Field(default_factory=list, max_length=20)
    # Filled in by the server while preparing; the model does not choose it.
    run_id: str | None = None


class AddPinPayload(ToolArgs):
    text: str = Field(min_length=1, max_length=500)
    step_id: str | None = Field(None, description="Remind when the run reaches this step")
    run_id: str | None = None


class CheckStepPayload(ToolArgs):
    step_id: str
    checked: bool = True
    run_id: str | None = None


class _RunProposal:
    """Shared binding of a proposal to the run, and the version of it, the player can see."""

    def __init__(self, runs: RunEngine) -> None:
        self._runs = runs

    def _bind(self, ctx: ToolContext, payload: Any) -> Run:
        run = open_run(ctx, self._runs)
        if run is None:
            raise ValidationFailedError("There is no active run to change")
        payload.run_id = run.id
        return run


def _require(run_id: str | None, version: int | None) -> tuple[str, int]:
    if run_id is None or version is None:
        raise ValidationFailedError("This change needs a run and the version it was based on")
    return run_id, version


class PushDetourProposal(_RunProposal):
    proposal_type: ProposalType = "push_detour"
    description = "Pause the current run and start a side task, returning to it afterwards."
    payload = PushDetourPayload

    def prepare(self, ctx: ToolContext, payload: PushDetourPayload) -> tuple[str, int]:
        run = self._bind(ctx, payload)
        if run.status != "active":
            raise ValidationFailedError("Detours can only start from the active run")
        return f"Start detour “{payload.title}” from {run.title}", run.version

    def apply(
        self,
        conn: sqlite3.Connection,
        account: AccountContext,
        payload: PushDetourPayload,
        expected_version: int | None,
        now: str,
    ) -> AppliedAction:
        run_id, version = _require(payload.run_id, expected_version)
        draft = RunDraft(
            module_id="core",
            title=payload.title,
            steps=[StepDraft(title=step) for step in payload.steps if step.strip()],
        )
        detour = push_detour_in(conn, account, run_id, draft, version, now)
        return AppliedAction(
            message=f"Started detour “{detour.title}”",
            run_id=detour.id,
            undo={"run_id": detour.id},
            post_apply_version=detour.version,
        )

    def undo(
        self,
        conn: sqlite3.Connection,
        account: AccountContext,
        undo: dict[str, Any],
        post_apply_version: int,
        now: str,
    ) -> AppliedAction:
        parent = finish_in(conn, account, undo["run_id"], post_apply_version, "archived", now)
        return AppliedAction(message=f"Back to {parent.title}", run_id=parent.id)


class AddPinProposal(_RunProposal):
    proposal_type: ProposalType = "add_pin"
    description = "Pin a reminder to the current run, optionally for when a later step comes up."
    payload = AddPinPayload

    def prepare(self, ctx: ToolContext, payload: AddPinPayload) -> tuple[str, int]:
        run = self._bind(ctx, payload)
        step = _step_title(run, payload.step_id) if payload.step_id else None
        when = f" (at “{step}”)" if step else ""
        return f"Pin “{payload.text}”{when}", run.version

    def apply(
        self,
        conn: sqlite3.Connection,
        account: AccountContext,
        payload: AddPinPayload,
        expected_version: int | None,
        now: str,
    ) -> AppliedAction:
        run_id, version = _require(payload.run_id, expected_version)
        run, pin_id = add_pin_in(conn, account, run_id, payload.text, payload.step_id, version, now)
        return AppliedAction(
            message="Pinned",
            run_id=run.id,
            undo={"run_id": run.id, "pin_id": pin_id},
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
        run_id = undo["run_id"]
        delete_pin_in(conn, account, run_id, undo["pin_id"], post_apply_version, now)
        return AppliedAction(message="Pin removed", run_id=run_id)


class CheckStepProposal(_RunProposal):
    proposal_type: ProposalType = "set_step_checked"
    description = "Tick or untick one step of the current run. Use a step_id from the run."
    payload = CheckStepPayload

    def prepare(self, ctx: ToolContext, payload: CheckStepPayload) -> tuple[str, int]:
        run = self._bind(ctx, payload)
        if run.open_detour_id:
            raise ValidationFailedError("This run is waiting for its detour to finish")
        verb = "Tick" if payload.checked else "Untick"
        return f"{verb} “{_step_title(run, payload.step_id)}”", run.version

    def apply(
        self,
        conn: sqlite3.Connection,
        account: AccountContext,
        payload: CheckStepPayload,
        expected_version: int | None,
        now: str,
    ) -> AppliedAction:
        run_id, version = _require(payload.run_id, expected_version)
        before = get_run(conn, account, run_id)
        run = set_step_checked_in(
            conn, account, run_id, payload.step_id, payload.checked, version, now
        )
        return AppliedAction(
            message="Step ticked" if payload.checked else "Step unticked",
            run_id=run_id,
            undo={
                "run_id": run_id,
                "step": StepState.of(before, payload.step_id).model_dump(),
            },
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
        run_id, before = undo["run_id"], StepState(**undo["step"])
        restore_step_in(conn, account, run_id, before, post_apply_version, now)
        return AppliedAction(message="Step restored", run_id=run_id)


def _step_title(run: Run, step_id: str) -> str:
    for step in run.steps:
        if step.id == step_id:
            return step.title
    raise NotFoundError("That step is not part of the current run")
