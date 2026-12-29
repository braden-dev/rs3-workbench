"""The boundary every model provider sits behind."""

from collections.abc import AsyncIterator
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

    async def complete_stream(self, request: TurnRequest) -> AsyncIterator[str | TurnResponse]:
        """The same turn, with its text in pieces as the model writes it and, last of all, the
        response that ``complete_turn`` would have given. That one is what counts: the pieces
        are only there to be looked at in the meantime.

        For a provider that inherits this, everything comes at the end.
        """
        response = await self.complete_turn(request)
        if response.text:
            yield response.text
        yield response

    async def list_models(self) -> list[ModelInfo]: ...

    async def health(self) -> ProviderHealth: ...
