"""The Ask bar, provider profiles, and applying what the AI suggests."""

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field

from rs3_workbench.api.deps import AccountDep, AdminOnly, PrincipalDep
from rs3_workbench.api.routes import ServicesDep
from rs3_workbench.api.security import is_direct_loopback
from rs3_workbench.errors import ForbiddenError, UpstreamError
from rs3_workbench.llm.orchestrator import AskResult
from rs3_workbench.llm.proposals import ExecutionResult
from rs3_workbench.llm.registry import LlmProfile, ProfileDraft
from rs3_workbench.llm.schemas import ActionProposal, ModelInfo, ProposalId, ProviderHealth

router = APIRouter(tags=["ai"])


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    # The run on screen, so "what's next?" means something.
    run_id: str | None = None
    quest_page: str | None = Field(None, min_length=1, max_length=150, pattern=r"\S")
    # None uses the default profile.
    profile_id: str | None = None


class UndoRequest(BaseModel):
    proposal_id: ProposalId
    # As returned when it was applied. Not the latest version: that would hide later edits.
    post_apply_version: int


class ProviderStatus(BaseModel):
    profile: LlmProfile
    is_offline: bool
    health: ProviderHealth


@router.post("/ask")
async def ask(
    services: ServicesDep, ctx: AccountDep, request: Request, body: AskRequest
) -> AskResult:
    profile = services.providers.profile(body.profile_id)
    return await services.orchestrator.ask(
        ctx,
        body.question,
        services.providers.adapter(profile),
        model=profile.model,
        enable_thinking=profile.enable_thinking,
        run_id=body.run_id,
        quest_page=body.quest_page,
        is_local_request=is_direct_loopback(request),
    )


@router.post("/proposals/apply")
def apply_proposal(
    services: ServicesDep, ctx: AccountDep, proposal: ActionProposal
) -> ExecutionResult:
    """Apply once; repeating the same proposal returns the first result."""
    return services.proposals.apply(ctx.account.id, proposal)


@router.post("/proposals/undo")
def undo_proposal(services: ServicesDep, ctx: AccountDep, body: UndoRequest) -> ExecutionResult:
    return services.proposals.undo(ctx.account.id, body.proposal_id, body.post_apply_version)


@router.get("/llm/profiles", dependencies=[AdminOnly])
def list_profiles(services: ServicesDep) -> list[LlmProfile]:
    return services.providers.profiles()


@router.post("/llm/profiles", status_code=201, dependencies=[AdminOnly])
def create_profile(services: ServicesDep, draft: ProfileDraft) -> LlmProfile:
    return services.providers.save(draft)


@router.put("/llm/profiles/{profile_id}", dependencies=[AdminOnly])
def update_profile(services: ServicesDep, profile_id: str, draft: ProfileDraft) -> LlmProfile:
    return services.providers.save(draft, profile_id)


@router.delete("/llm/profiles/{profile_id}", status_code=204, dependencies=[AdminOnly])
def delete_profile(services: ServicesDep, profile_id: str) -> Response:
    services.providers.delete(profile_id)
    return Response(status_code=204)


@router.post("/llm/profiles/{profile_id}/default", dependencies=[AdminOnly])
def make_default(services: ServicesDep, profile_id: str) -> LlmProfile:
    return services.providers.make_default(profile_id)


@router.get("/llm/status")
async def status(services: ServicesDep, principal: PrincipalDep) -> ProviderStatus:
    """The default provider and whether it answers right now."""
    profile = services.providers.profile()
    try:
        health = await services.providers.adapter(profile).health()
    except ForbiddenError as exc:
        health = ProviderHealth(ok=False, detail=exc.message)
    if not principal.is_admin:
        # Addresses inside the home network are the administrator's business.
        profile = profile.model_copy(update={"base_url": None})
        health = ProviderHealth(ok=health.ok)
    return ProviderStatus(
        profile=profile,
        is_offline=profile.adapter_type == "null" or not health.ok,
        health=health,
    )


@router.get("/llm/destinations", dependencies=[AdminOnly])
def list_destinations(services: ServicesDep) -> list[str]:
    """The model servers that profiles may use. Set through the environment."""
    return services.providers.destinations.urls


@router.post("/llm/models", dependencies=[AdminOnly])
async def discover_models(services: ServicesDep, draft: ProfileDraft) -> list[ModelInfo]:
    """Ask a provider for its models, before the profile is saved."""
    adapter = services.providers.adapter(draft)
    try:
        return await adapter.list_models()
    except Exception as exc:
        raise UpstreamError(f"Could not list models ({type(exc).__name__})") from exc
