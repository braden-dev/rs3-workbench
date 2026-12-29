"""Anthropic's Messages API through the official SDK."""

from collections.abc import AsyncIterator
from typing import Any

import anthropic

from rs3_workbench.llm.schemas import (
    ChatMessage,
    ModelInfo,
    ProviderHealth,
    StopReason,
    ToolCall,
    TurnRequest,
    TurnResponse,
    Usage,
)

DEFAULT_BASE_URL = "https://api.anthropic.com"
DEFAULT_MODEL = "claude-opus-5-6"

_STOP_REASONS: dict[str, StopReason] = {
    "end_turn": "end_turn",
    "stop_sequence": "end_turn",
    "tool_use": "tool_use",
    "max_tokens": "max_tokens",
    "refusal": "refusal",
}
_NO_KEY = "ANTHROPIC_API_KEY is not set on the server"
_CUT_SHORT = "Anthropic stopped halfway through its answer"
# Predate the effort parameter and reject it.
_WITHOUT_EFFORT = ("claude-haiku-4-5", "claude-sonnet-4-5")


class AnthropicAPIAdapter:
    provider_id = "anthropic"
    supports_tools = True

    def __init__(
        self,
        *,
        api_key: str | None,
        base_url: str = DEFAULT_BASE_URL,
        http_client: Any = None,
    ) -> None:
        # The key is passed explicitly, so an unrelated login on this machine is never used.
        self._client = (
            anthropic.AsyncAnthropic(
                api_key=api_key,
                base_url=base_url,
                max_retries=1,
                # Unlike the SDK's own client, don't follow redirects: only the approved address
                # may be contacted.
                http_client=http_client
                or anthropic.DefaultAsyncHttpxClient(follow_redirects=False),
            )
            if api_key
            else None
        )

    async def complete_turn(self, request: TurnRequest) -> TurnResponse:
        if self._client is None:
            return TurnResponse.failure(_NO_KEY)
        try:
            return from_wire(
                await self._client.messages.create(**_body(request), timeout=request.deadline_s)
            )
        except anthropic.APIError as exc:
            return _failure(exc)

    async def complete_stream(self, request: TurnRequest) -> AsyncIterator[str | TurnResponse]:
        if self._client is None:
            yield TurnResponse.failure(_NO_KEY)
            return
        try:
            async with self._client.messages.stream(
                **_body(request), timeout=request.deadline_s
            ) as stream:
                async for text in stream.text_stream:
                    yield text
                message = await stream.get_final_message()
            if message.stop_reason is None:
                yield TurnResponse.failure(_CUT_SHORT)
            else:
                yield from_wire(message)
        except anthropic.APIError as exc:
            yield _failure(exc)
        except (AssertionError, ValueError):
            # What the SDK makes of a stream that ends too soon, or of arguments that aren't JSON.
            yield TurnResponse.failure(_CUT_SHORT)

    async def list_models(self) -> list[ModelInfo]:
        if self._client is None:
            return []
        page = await self._client.models.list(limit=100)
        return [ModelInfo(id=m.id, display_name=m.display_name) for m in page.data]

    async def health(self) -> ProviderHealth:
        if self._client is None:
            return ProviderHealth(ok=False, detail=_NO_KEY)
        try:
            models = await self.list_models()
        except anthropic.APIError as exc:
            return ProviderHealth(ok=False, detail=type(exc).__name__)
        return ProviderHealth(ok=True, detail=f"{len(models)} models available")


def _body(request: TurnRequest) -> dict[str, Any]:
    system, messages = to_wire(request.messages)
    body: dict[str, Any] = {
        "model": request.model or DEFAULT_MODEL,
        "messages": messages,
        # Reasoning counts towards this limit, so leave room for it.
        "max_tokens": max(request.max_output_tokens, 16000),
    }
    if system:
        body["system"] = system
    if request.tools:
        body["tools"] = [
            {
                "name": tool.name,
                "description": tool.description,
                "input_schema": tool.parameters,
            }
            for tool in request.tools
        ]
        body["tool_choice"] = {"type": request.tool_choice}
    # Current models reject an explicit "disabled", so lower effort is the way to say it.
    if not body["model"].startswith(_WITHOUT_EFFORT):
        body["output_config"] = {"effort": "medium" if request.enable_thinking else "low"}
        if request.enable_thinking:
            body["thinking"] = {"type": "adaptive"}
    return body


def _failure(error: anthropic.APIError) -> TurnResponse:
    match error:
        case anthropic.APITimeoutError():
            message = "Anthropic did not answer in time"
        case anthropic.APIConnectionError():
            message = "Could not reach Anthropic"
        case anthropic.AuthenticationError():
            message = "Anthropic rejected the API key"
        case anthropic.RateLimitError():
            message = "Anthropic's rate limit was reached; try again shortly"
        case anthropic.APIStatusError():
            message = f"Anthropic answered HTTP {error.status_code}: {error.message}"
        case _:
            message = "Anthropic sent a response that makes no sense"
    return TurnResponse.failure(message)


def to_wire(messages: list[ChatMessage]) -> tuple[str, list[dict[str, Any]]]:
    """Split out the system prompt and order blocks the way the API requires.

    Every ``tool_use`` in an assistant turn must be answered in the very next user turn, by
    ``tool_result`` blocks that come before any text.
    """
    system = "\n\n".join(m.text for m in messages if m.role == "system" and m.text)
    wire: list[dict[str, Any]] = []
    for message in messages:
        match message.role:
            case "system":
                continue
            case "assistant":
                blocks = message.provider_blocks or [
                    *([{"type": "text", "text": message.text}] if message.text else []),
                    *(
                        {
                            "type": "tool_use",
                            "id": call.id,
                            "name": call.name,
                            "input": call.arguments,
                        }
                        for call in message.tool_calls
                    ),
                ]
                wire.append({"role": "assistant", "content": blocks})
            case "tool":
                results = [
                    {
                        "type": "tool_result",
                        "tool_use_id": result.call_id,
                        "content": result.content,
                        **({"is_error": True} if result.is_error else {}),
                    }
                    for result in message.tool_results
                ]
                wire.append({"role": "user", "content": results})
            case "user":
                text = {"type": "text", "text": message.text}
                if wire and wire[-1]["role"] == "user":
                    wire[-1]["content"].append(text)  # follows any tool results
                else:
                    wire.append({"role": "user", "content": [text]})
    return system, wire


def from_wire(message: anthropic.types.Message) -> TurnResponse:
    stop = _STOP_REASONS.get(message.stop_reason or "end_turn", "error")
    return TurnResponse(
        text="".join(block.text for block in message.content if block.type == "text").strip(),
        tool_calls=[
            ToolCall(id=block.id, name=block.name, arguments=dict(block.input))
            for block in message.content
            if block.type == "tool_use"
        ]
        if stop == "tool_use"
        else [],
        stop_reason=stop,
        error=f"Unexpected stop: {message.stop_reason}" if stop == "error" else None,
        usage=Usage(
            input_tokens=message.usage.input_tokens, output_tokens=message.usage.output_tokens
        ),
        provider_blocks=[block.model_dump(exclude_none=True) for block in message.content],
    )
