"""Any server speaking OpenAI's chat completions API: llama-swap, Ollama, vLLM, OpenRouter…"""

import json
from collections.abc import AsyncIterator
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
_REASONING_STARTS, _REASONING_ENDS = "<think>", "</think>"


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
        try:
            body = await self._body(request)
            async with self._client(request.deadline_s) as client:
                response = await client.post(self._completions_url, json=body)
            if response.status_code != 200:
                return TurnResponse.failure(_describe_error(response))
            return _from_wire(response.json())
        except (httpx.HTTPError, *_NOT_OPENAI_SHAPED) as exc:
            return _failure(exc)

    async def complete_stream(self, request: TurnRequest) -> AsyncIterator[str | TurnResponse]:
        try:
            # Not asking for the usage: `stream_options` is one more thing a server may refuse.
            body = {**await self._body(request), "stream": True}
            async with (
                self._client(request.deadline_s) as client,
                client.stream("POST", self._completions_url, json=body) as response,
            ):
                if response.status_code != 200:
                    await response.aread()
                    yield TurnResponse.failure(_describe_error(response))
                    return
                if "text/event-stream" not in response.headers.get("content-type", ""):
                    # A server that doesn't stream answers as if it hadn't been asked to.
                    await response.aread()
                    whole = _from_wire(response.json())
                    if whole.text:
                        yield whole.text
                    yield whole
                    return
                turn = _StreamedTurn()
                async for data in _events(response):
                    if text := turn.add(json.loads(data)):
                        yield text
                yield turn.response()
        except (httpx.HTTPError, *_NOT_OPENAI_SHAPED) as exc:
            yield _failure(exc)

    @property
    def _completions_url(self) -> str:
        return f"{self._base_url}/chat/completions"

    async def _body(self, request: TurnRequest) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": request.model or (await self.list_models())[0].id,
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
        return body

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


_NOT_OPENAI_SHAPED = (KeyError, IndexError, TypeError, ValueError, AttributeError)


def _failure(error: Exception) -> TurnResponse:
    if isinstance(error, httpx.TimeoutException):
        return TurnResponse.failure("The model server did not answer in time")
    if isinstance(error, httpx.HTTPError):
        return TurnResponse.failure(f"Could not reach the model server ({type(error).__name__})")
    return TurnResponse.failure("The model server sent a response that isn't OpenAI-shaped")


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
        # Exactly what is let through of a stream. If it ended before the reasoning did, nothing.
        text=_WithoutReasoning().add(message.get("content") or "").strip(),
        tool_calls=calls,
        # Several local servers report "stop" alongside tool calls.
        stop_reason="tool_use" if calls and stop == "end_turn" else stop,
        usage=Usage(
            input_tokens=usage.get("prompt_tokens") or 0,
            output_tokens=usage.get("completion_tokens") or 0,
        ),
    )


async def _events(response: httpx.Response) -> AsyncIterator[str]:
    """The data of each event up to the one that says it's over.

    Not with ``aiter_lines``: that also ends a line at characters which JSON may have as they are.
    """
    rest = b""
    async for chunk in response.aiter_bytes():
        *lines, rest = (rest + chunk).split(b"\n")
        for line in lines:
            if (data := _data(line)) == _DONE:
                yield data
                return
            if data:
                yield data
    if data := _data(rest):
        yield data


_DONE = '"[DONE]"'


def _data(line: bytes) -> str:
    field, _, value = line.decode().rstrip("\r").partition(":")
    value = value.strip() if field == "data" else ""
    return _DONE if value == "[DONE]" else value


class _StreamedTurn:
    """Puts the pieces of a turn back together, into what it would have been in one."""

    def __init__(self) -> None:
        self._content = ""
        self._visible = _WithoutReasoning()
        self._calls: dict[int, dict[str, Any]] = {}
        self._finish_reason: str | None = None
        self._usage: dict[str, Any] | None = None
        self._is_done = False
        self._error: str | None = None

    def add(self, chunk: Any) -> str:
        """Returns what it adds to the text that the player may see."""
        if chunk == "[DONE]":
            self._is_done = True
            return ""
        if error := chunk.get("error"):
            detail = error.get("message", "") if isinstance(error, dict) else str(error)
            self._error = f"The model server gave up: {detail[:300]}"
            return ""
        self._usage = chunk.get("usage") or self._usage
        if not (choices := chunk.get("choices")):
            return ""
        self._finish_reason = choices[0].get("finish_reason") or self._finish_reason
        delta = choices[0].get("delta") or {}
        for raw in delta.get("tool_calls") or []:
            self._add_call(raw)
        content = delta.get("content") or ""
        self._content += content
        return self._visible.add(content)

    def _add_call(self, raw: dict[str, Any]) -> None:
        index = raw.get("index")
        if index is None:  # then each comes in one piece
            index = len(self._calls)
        call = self._calls.setdefault(
            index, {"id": None, "function": {"name": "", "arguments": ""}}
        )
        call["id"] = raw.get("id") or call["id"]
        function = raw.get("function") or {}
        call["function"]["name"] = function.get("name") or call["function"]["name"]
        if arguments := function.get("arguments"):
            is_text = isinstance(arguments, str)
            call["function"]["arguments"] = (
                call["function"]["arguments"] + arguments if is_text else arguments
            )

    def response(self) -> TurnResponse:
        if self._error:
            return TurnResponse.failure(self._error)
        if not self._is_done and self._finish_reason is None:
            return TurnResponse.failure("The model server stopped halfway through its answer")
        message = {
            "content": self._content,
            "tool_calls": [self._calls[index] for index in sorted(self._calls)],
        }
        choice = {"message": message, "finish_reason": self._finish_reason}
        return _from_wire({"choices": [choice], "usage": self._usage})


class _WithoutReasoning:
    """Holds text back for as long as it is, or could still turn out to be, inline reasoning."""

    def __init__(self) -> None:
        self._held = ""
        self._is_answer = False

    def add(self, text: str) -> str:
        if self._is_answer:
            return text
        self._held = (self._held + text).lstrip()
        while self._held.startswith(_REASONING_STARTS):
            _, ends, rest = self._held.partition(_REASONING_ENDS)
            if not ends:
                return ""
            self._held = rest.lstrip()
        if _REASONING_STARTS.startswith(self._held):
            return ""
        self._is_answer = True
        return self._held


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
