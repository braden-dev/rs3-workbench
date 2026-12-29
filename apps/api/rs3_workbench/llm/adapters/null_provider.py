"""AI off. Every deterministic feature keeps working without it."""

from rs3_workbench.llm.ports import LLMPort
from rs3_workbench.llm.schemas import ModelInfo, ProviderHealth, TurnRequest, TurnResponse


class NullLLMAdapter(LLMPort):
    provider_id = "null"
    supports_tools = False

    async def complete_turn(self, request: TurnRequest) -> TurnResponse:
        return TurnResponse()

    async def list_models(self) -> list[ModelInfo]:
        return []

    async def health(self) -> ProviderHealth:
        return ProviderHealth(ok=True, detail="AI is off; running in deterministic mode")
