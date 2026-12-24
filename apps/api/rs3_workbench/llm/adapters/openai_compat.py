"""Any server speaking OpenAI's chat completions API: llama-swap, Ollama, vLLM, OpenRouter…"""

import json
import re
from typing import Any

import httpx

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

_STOP_REASONS: dict[str, StopReason] = {
    "stop": "end_turn",
    "tool_calls": "tool_use",
    "function_call": "tool_use",
    "length": "max_tokens",
    "content_filter": "refusal",
}
# Some local servers leave reasoning inline instead of in `reasoning_content`.
_INLINE_REASONING = re.compile(r"^\s*<think>.*?</think>\s*", re.DOTALL)


class OpenAICompatibleAdapter:
    provider_id = "openai_compat"
    supports_tools = True

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None = None,
        send_thinking_flag: bool = True,
        token_limit_field: str = "max_tokens",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._send_thinking_flag = send_thinking_flag
        self._token_limit_field = token_limit_field
        self._transport = transport

    def _client(self, timeout_s: float) -> httpx.AsyncClient:
        # Redirects are not followed: only the approved address may be contacted.
        return httpx.AsyncClient(
            headers=self._headers,
            timeout=timeout_s,
            transport=self._transport,
            follow_redirects=False,
        )

    async def complete_turn(self, request: TurnRequest) -> TurnResponse:
        body: dict[str, Any] = {
            "messages": [m for message in request.messages for m in _to_wire(message)],
            self._token_limit_field: request.max_output_tokens,
        }
        if request.tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": tool.parameters,
                    },
                }
                for tool in request.tools
            ]
            body["tool_choice"] = request.tool_choice
        if self._send_thinking_flag:
            # Qwen-style templates default to thinking on, so "off" has to be explicit too.
            body["chat_template_kwargs"] = {"enable_thinking": request.enable_thinking}
        try:
            body["model"] = request.model or (await self.list_models())[0].id
            async with self._client(request.deadline_s) as client:
                response = await client.post(f"{self._base_url}/chat/completions", json=body)
            if response.status_code != 200:
                return TurnResponse.failure(_describe_error(response))
            return _from_wire(response.json())
        except httpx.TimeoutException:
            return TurnResponse.failure("The model server did not answer in time")
        except httpx.HTTPError as exc:
            return TurnResponse.failure(f"Could not reach the model server ({type(exc).__name__})")
        except (KeyError, IndexError, TypeError, ValueError, AttributeError):
            return TurnResponse.failure("The model server sent a response that isn't OpenAI-shaped")

    # The first listed model doubles as the default when a profile names none.
    async def list_models(self) -> list[ModelInfo]:
        async with self._client(10) as client:
            response = await client.get(f"{self._base_url}/models")
            response.raise_for_status()
        return [
            ModelInfo(id=model["id"], display_name=model.get("name") or model["id"])
            for model in response.json()["data"]
        ]

    async def health(self) -> ProviderHealth:
        try:
            models = await self.list_models()
        except (httpx.HTTPError, httpx.InvalidURL, KeyError, TypeError, ValueError) as exc:
            return ProviderHealth(ok=False, detail=f"{self._base_url}: {type(exc).__name__}")
        return ProviderHealth(ok=True, detail=f"{len(models)} models available")


def _to_wire(message: ChatMessage) -> list[dict[str, Any]]:
    if message.role == "tool":
        # Unlike Anthropic, each result is its own message.
        return [
            {
                "role": "tool",
                "tool_call_id": result.call_id,
                "content": f"ERROR: {result.content}" if result.is_error else result.content,
            }
            for result in message.tool_results
        ]
    wire: dict[str, Any] = {"role": message.role, "content": message.text}
    if message.tool_calls:
        wire["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": json.dumps(call.arguments)},
            }
            for call in message.tool_calls
        ]
    return [wire]


def _from_wire(payload: dict[str, Any]) -> TurnResponse:
    choice = payload["choices"][0]
    message = choice["message"]
    calls = [_parse_call(raw, i) for i, raw in enumerate(message.get("tool_calls") or [])]
    usage = payload.get("usage") or {}
    stop = _STOP_REASONS.get(choice.get("finish_reason") or "stop", "end_turn")
    return TurnResponse(
        text=_INLINE_REASONING.sub("", message.get("content") or "").strip(),
        tool_calls=calls,
        # Several local servers report "stop" alongside tool calls.
        stop_reason="tool_use" if calls and stop == "end_turn" else stop,
        usage=Usage(
            input_tokens=usage.get("prompt_tokens") or 0,
            output_tokens=usage.get("completion_tokens") or 0,
        ),
    )


def _parse_call(raw: dict[str, Any], index: int) -> ToolCall:
    function = raw["function"]
    call_id = raw.get("id") or f"call_{index}"
    arguments = function.get("arguments")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments or "{}")
        except ValueError:
            return ToolCall(
                id=call_id, name=function["name"], parse_error="Arguments were not valid JSON"
            )
    if not isinstance(arguments, dict):
        return ToolCall(
            id=call_id, name=function["name"], parse_error="Arguments must be a JSON object"
        )
    return ToolCall(id=call_id, name=function["name"], arguments=arguments)


def _describe_error(response: httpx.Response) -> str:
    detail = ""
    try:
        error = response.json().get("error")
        detail = error.get("message", "") if isinstance(error, dict) else str(error or "")
    except (ValueError, AttributeError):
        pass
    summary = f"The model server answered HTTP {response.status_code}"
    return f"{summary}: {detail[:300]}" if detail else summary
