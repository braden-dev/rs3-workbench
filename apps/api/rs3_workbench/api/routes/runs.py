"""Runs, steps, detours and pins, all personal. Every change names the version it was based on."""

from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from rs3_workbench.api.deps import AccountDep
from rs3_workbench.api.routes import ServicesDep
from rs3_workbench.core.runs import Run, RunDraft, RunSummary
from rs3_workbench.core.steps import StepDraft

router = APIRouter(prefix="/runs", tags=["runs"])


class Versioned(BaseModel):
    expected_version: int


class CustomRun(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    target_entity: str | None = None
    steps: list[str] = Field(default_factory=list, max_length=200)

    def to_draft(self) -> RunDraft:
        return RunDraft(
            module_id="core",
            title=self.title,
            target_entity=self.target_entity,
            steps=[StepDraft(title=step.strip()) for step in self.steps if step.strip()],
        )


class StartRun(CustomRun):
    # Runs are personal; asking for a shared one is an error, not a silently private run.
    model_config = ConfigDict(extra="forbid")


class PushDetour(CustomRun, Versioned):
    pass


class FinishRun(Versioned):
    outcome: Literal["completed", "archived"] = "completed"


class CheckStep(Versioned):
    checked: bool


class ActivateStep(Versioned):
    step_id: str


class PinDraft(Versioned):
    text: str = Field(min_length=1, max_length=500)
    trigger_step_id: str | None = None


class PinState(Versioned):
    resolved: bool


@router.get("")
def list_runs(
    services: ServicesDep, ctx: AccountDep, include_closed: bool = False
) -> list[RunSummary]:
    return services.runs.list_runs(ctx, include_closed=include_closed)


@router.post("", status_code=201)
def start_run(services: ServicesDep, ctx: AccountDep, body: StartRun) -> Run:
    return services.runs.start(ctx, body.to_draft())


@router.get("/{run_id}")
def get_run(services: ServicesDep, ctx: AccountDep, run_id: str) -> Run:
    return services.runs.get(ctx, run_id)


@router.post("/{run_id}/detours", status_code=201)
def push_detour(services: ServicesDep, ctx: AccountDep, run_id: str, body: PushDetour) -> Run:
    return services.runs.push_detour(ctx, run_id, body.to_draft(), body.expected_version)


@router.post("/{run_id}/finish")
def finish_run(services: ServicesDep, ctx: AccountDep, run_id: str, body: FinishRun) -> Run:
    """Close a run. For a detour this pops back, and the parent is returned."""
    return services.runs.finish(ctx, run_id, body.expected_version, outcome=body.outcome)


@router.post("/{run_id}/pause")
def pause_run(services: ServicesDep, ctx: AccountDep, run_id: str, body: Versioned) -> Run:
    return services.runs.pause(ctx, run_id, body.expected_version)


@router.post("/{run_id}/resume")
def resume_run(services: ServicesDep, ctx: AccountDep, run_id: str, body: Versioned) -> Run:
    return services.runs.resume(ctx, run_id, body.expected_version)


@router.put("/{run_id}/steps/{step_id}")
def check_step(
    services: ServicesDep, ctx: AccountDep, run_id: str, step_id: str, body: CheckStep
) -> Run:
    return services.runs.set_step_checked(ctx, run_id, step_id, body.checked, body.expected_version)


@router.put("/{run_id}/active-step")
def set_active_step(services: ServicesDep, ctx: AccountDep, run_id: str, body: ActivateStep) -> Run:
    return services.runs.set_active_step(ctx, run_id, body.step_id, body.expected_version)


@router.post("/{run_id}/pins", status_code=201)
def add_pin(services: ServicesDep, ctx: AccountDep, run_id: str, body: PinDraft) -> Run:
    return services.runs.add_pin(
        ctx, run_id, body.text, body.trigger_step_id, body.expected_version
    )


@router.put("/{run_id}/pins/{pin_id}")
def resolve_pin(
    services: ServicesDep, ctx: AccountDep, run_id: str, pin_id: str, body: PinState
) -> Run:
    return services.runs.resolve_pin(ctx, run_id, pin_id, body.resolved, body.expected_version)


@router.delete("/{run_id}/pins/{pin_id}")
def delete_pin(
    services: ServicesDep, ctx: AccountDep, run_id: str, pin_id: str, expected_version: int
) -> Run:
    return services.runs.delete_pin(ctx, run_id, pin_id, expected_version)
