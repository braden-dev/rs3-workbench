"""The boundary every model provider sits behind."""

from typing import Protocol

from rs3_workbench.llm.schemas import ModelInfo, ProviderHealth, TurnRequest, TurnResponse


class LLMPort(Protocol):
    """One turn in, one turn out. Adapters never loop, execute tools or touch app state.

    Expected failures (unreachable, refused, timed out, malformed) come back as a
    ``TurnResponse`` with ``stop_reason="error"``. Cancellation propagates.
    """

    provider_id: str
    # False for text-only providers; the orchestrator then supplies evidence in the prompt.
    supports_tools: bool

    async def complete_turn(self, request: TurnRequest) -> TurnResponse: ...

    async def list_models(self) -> list[ModelInfo]: ...

    async def health(self) -> ProviderHealth: ...
