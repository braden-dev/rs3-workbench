"""Gate 5a: each provider adapter, against its real wire format."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import anthropic
import httpx
import httpx2
import pytest

from rs3_workbench.config import Settings
from rs3_workbench.db.connection import open_workspace
from rs3_workbench.errors import ForbiddenError
from rs3_workbench.llm.adapters.anthropic_api import AnthropicAPIAdapter
from rs3_workbench.llm.adapters.null_provider import NullLLMAdapter
from rs3_workbench.llm.adapters.openai_compat import OpenAICompatibleAdapter
from rs3_workbench.llm.ports import LLMPort
from rs3_workbench.llm.registry import ProfileDraft, ProviderRegistry
from rs3_workbench.llm.schemas import (
    ChatMessage,
    ToolCall,
    ToolResult,
    ToolSpec,
    TurnRequest,
    TurnResponse,
)
from tests.fakes import DONE, EVENT_STREAM

TOOL = ToolSpec(name="look", description="Look", parameters={"type": "object", "properties": {}})


def turn(**overrides: Any) -> TurnRequest:
    values = {
        "messages": [
            ChatMessage(role="system", text="Be brief."),
            ChatMessage(role="user", text="Hello"),
        ],
        "model": "test-model",
        "deadline_s": 5,
        **overrides,
    }
    return TurnRequest(**values)


TWO_CALLS = [
    ChatMessage(role="user", text="Hello"),
    ChatMessage(
        role="assistant",
        text="Checking.",
        tool_calls=[
            ToolCall(id="a", name="look", arguments={"q": 1}),
            ToolCall(id="b", name="look"),
        ],
    ),
    ChatMessage(
        role="tool",
        tool_results=[
            ToolResult(call_id="a", name="look", content="found"),
            ToolResult(call_id="b", name="look", content="broke", is_error=True),
        ],
    ),
    ChatMessage(role="user", text="Go on"),
]


async def streamed(adapter: LLMPort, request: TurnRequest) -> tuple[list[str], TurnResponse]:
    """The pieces of the text, and what comes after them."""
    *pieces, last = [piece async for piece in adapter.complete_stream(request)]
    assert isinstance(last, TurnResponse)
    assert all(isinstance(piece, str) for piece in pieces)
    return pieces, last  # type: ignore[return-value]


async def test_null_provider_says_nothing() -> None:
    adapter = NullLLMAdapter()
    assert (await adapter.complete_turn(turn())).text == ""
    assert await adapter.list_models() == []
    assert (await adapter.health()).ok is True
    assert await streamed(adapter, turn()) == ([], TurnResponse())


async def test_a_provider_that_can_not_stream_says_it_all_at_once() -> None:
    class Slow(NullLLMAdapter):
        async def complete_turn(self, request: TurnRequest) -> TurnResponse:
            return TurnResponse(text="Everything")

    assert await streamed(Slow(), turn()) == (["Everything"], TurnResponse(text="Everything"))


# ------------------------------------------------------------------ OpenAI-compatible


class OpenAIServer:
    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.requests: list[httpx.Request] = []

    @property
    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(r.content) for r in self.requests if r.content]

    def adapter(self, **options: Any) -> OpenAICompatibleAdapter:
        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            if request.url.path.endswith("/models"):
                return httpx.Response(200, json={"data": [{"id": "first"}, {"id": "second"}]})
            reply = self.replies.pop(0)
            return reply if isinstance(reply, httpx.Response) else httpx.Response(200, json=reply)

        transport = httpx.MockTransport(handle)
        return OpenAICompatibleAdapter(base_url="http://pc:8888/v1", transport=transport, **options)


def completion(content: str | None = None, *, finish: str = "stop", **message: Any) -> Any:
    return {
        "choices": [{"message": {"content": content, **message}, "finish_reason": finish}],
        "usage": {"prompt_tokens": 7, "completion_tokens": 3},
    }


async def test_openai_text_turn() -> None:
    server = OpenAIServer(completion("<think>hmm</think>\nHi there"))
    response = await server.adapter().complete_turn(turn(enable_thinking=False))
    assert (response.text, response.stop_reason) == ("Hi there", "end_turn")
    assert response.usage.input_tokens == 7
    (body,) = server.bodies
    assert body["messages"][0] == {"role": "system", "content": "Be brief."}
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert "tools" not in body
    assert "authorization" not in server.requests[0].headers


async def test_openai_tool_round_trip() -> None:
    call = {"id": "x", "type": "function", "function": {"name": "look", "arguments": '{"q": 2}'}}
    broken = {"id": "y", "type": "function", "function": {"name": "look", "arguments": "{oops"}}
    # Some local servers finish with "stop" even though they made calls.
    server = OpenAIServer(completion(tool_calls=[call, broken]))
    response = await server.adapter().complete_turn(turn(messages=TWO_CALLS, tools=[TOOL]))
    assert response.stop_reason == "tool_use"
    assert response.tool_calls[0].arguments == {"q": 2}
    assert response.tool_calls[1].parse_error
    messages = server.bodies[0]["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant", "tool", "tool", "user"]
    assert [m["tool_call_id"] for m in messages[2:4]] == ["a", "b"]
    assert messages[1]["tool_calls"][0]["function"]["arguments"] == '{"q": 1}'


async def test_openai_uses_the_first_model_when_none_is_named() -> None:
    server = OpenAIServer(completion("ok"))
    adapter = server.adapter(api_key="secret")
    await adapter.complete_turn(turn(model=""))
    assert server.bodies[0]["model"] == "first"
    assert server.requests[-1].headers["authorization"] == "Bearer secret"
    assert [m.id for m in await adapter.list_models()] == ["first", "second"]


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(500, json={"error": {"message": "out of memory"}}),
        httpx.Response(200, json={"unexpected": True}),
        httpx.Response(200, text="<html>"),
    ],
)
async def test_openai_failures_are_reported_not_raised(reply: httpx.Response) -> None:
    response = await OpenAIServer(reply).adapter().complete_turn(turn())
    assert response.stop_reason == "error"
    assert response.error


def sse(*chunks: Any, end: bytes = DONE, line: str = "\n") -> httpx.Response:
    text = "".join(f"data: {json.dumps(chunk, ensure_ascii=False)}{line}{line}" for chunk in chunks)
    return httpx.Response(200, headers=EVENT_STREAM, content=text.encode() + end)


def delta(finish: str | None = None, **changes: Any) -> dict[str, Any]:
    return {"choices": [{"index": 0, "delta": changes, "finish_reason": finish}]}


async def test_openai_streams_text() -> None:
    usage = {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 3}}
    pieces = [delta(role="assistant"), delta(content="Hi\u2028"), delta(content="\x85 thére")]
    server = OpenAIServer(sse(*pieces, delta("stop"), usage, line="\r\n"))
    shown, response = await streamed(server.adapter(), turn())
    assert shown == ["Hi\u2028", "\x85 thére"]
    assert (response.text, response.stop_reason) == ("Hi\u2028\x85 thére", "end_turn")
    assert response.usage.output_tokens == 3
    assert server.bodies[0]["stream"] is True
    assert server.bodies[0]["messages"][0]["content"] == "Be brief."


@pytest.mark.parametrize(
    ("pieces", "shown"),
    [
        (["<th", "ink>hm", "m</thi", "nk>", "\n\nHi", " there"], ["Hi", " there"]),
        (["\n <think>x</think> Hi there"], ["Hi there"]),
        (["<", "b> Hi there"], ["<b> Hi there"]),
        (["Hi <think>", " there"], ["Hi <think>", " there"]),
        (["<think>x</think>\n<th", "ink>y</think> Hi"], ["Hi"]),
        (["<think>x</think> "], []),
        (["<think>never ", "ends"], []),
        (["\n<thi"], []),
    ],
)
async def test_openai_reasoning_is_no_part_of_the_answer(
    pieces: list[str], shown: list[str]
) -> None:
    """However it comes: in pieces, whole although pieces were asked for, or simply whole."""
    whole = completion("".join(pieces))
    whole["choices"][0]["finish_reason"] = "length"
    chunks = [delta(content=piece) for piece in pieces]
    adapter = OpenAIServer(sse(*chunks, delta("length")), whole, whole).adapter()
    told, response = await streamed(adapter, turn())
    assert told == shown
    answer = "".join(shown).strip()
    assert (response.text, response.stop_reason) == (answer, "max_tokens")
    told, response = await streamed(adapter, turn())
    assert (told, response.text) == ([answer] if answer else [], answer)
    response = await adapter.complete_turn(turn())
    assert (response.text, response.stop_reason) == (answer, "max_tokens")


async def test_openai_puts_streamed_calls_together() -> None:
    def call(index: int | None, **function: Any) -> dict[str, Any]:
        place = {} if index is None else {"index": index, "id": f"id{index}"}
        return delta(tool_calls=[{**place, "function": function}])

    server = OpenAIServer(
        sse(
            delta(content="Let me see."),
            call(0, name="look", arguments='{"q"'),
            call(1, name="look", arguments=""),
            call(0, arguments=": 2}"),
            call(1, arguments="{oops"),
            delta("stop"),
        ),
        # Without numbers, as from servers that send each call whole.
        sse(call(None, name="look", arguments="{}"), call(None, name="see"), delta("tool_calls")),
    )
    adapter = server.adapter()
    shown, response = await streamed(adapter, turn(tools=[TOOL]))
    assert shown == ["Let me see."]
    assert response.stop_reason == "tool_use"
    first, second = response.tool_calls
    assert (first.id, first.name, first.arguments) == ("id0", "look", {"q": 2})
    assert second.parse_error
    _, response = await streamed(adapter, turn(tools=[TOOL]))
    assert [c.name for c in response.tool_calls] == ["look", "see"]
    assert len({c.id for c in response.tool_calls}) == 2


async def test_openai_servers_that_do_not_stream_will_do() -> None:
    shown, response = await streamed(OpenAIServer(completion("Hi")).adapter(), turn())
    assert (shown, response.text) == (["Hi"], "Hi")


@pytest.mark.parametrize(
    ("reply", "error"),
    [
        (httpx.Response(500, json={"error": {"message": "out of memory"}}), "out of memory"),
        (httpx.Response(200, text="<html>"), "isn't OpenAI-shaped"),
        (sse(delta(content="Hi"), {"error": {"message": "overloaded"}}), "overloaded"),
        (sse(delta(content="Hi"), end=b""), "halfway"),
        (sse(delta(content="Hi"), end=b"data: {oops\n\n"), "isn't OpenAI-shaped"),
        (sse({"choices": ["what"]}), "isn't OpenAI-shaped"),
    ],
)
async def test_openai_broken_streams_are_reported_not_raised(
    reply: httpx.Response, error: str
) -> None:
    _, response = await streamed(OpenAIServer(reply).adapter(), turn())
    assert (response.stop_reason, response.text) == ("error", "")
    assert error in (response.error or "")


async def test_openai_streams_do_not_follow_redirects() -> None:
    elsewhere = httpx.Response(307, headers={"Location": "http://evil.example/v1"})
    server = OpenAIServer(elsewhere)
    _, response = await streamed(server.adapter(api_key="secret"), turn())
    assert "307" in (response.error or "")
    assert [r.url.host for r in server.requests] == ["pc"]


# --------------------------------------------------------------------------- Anthropic


class AnthropicServer:
    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.bodies: list[dict[str, Any]] = []

    def adapter(self) -> AnthropicAPIAdapter:
        def handle(request: httpx2.Request) -> httpx2.Response:
            self.bodies.append(json.loads(request.content))
            reply = self.replies.pop(0)
            return reply if isinstance(reply, httpx2.Response) else httpx2.Response(200, json=reply)

        client = anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handle))
        return AnthropicAPIAdapter(api_key="test-key", http_client=client)


def anthropic_message(*content: dict[str, Any], stop: str = "end_turn") -> dict[str, Any]:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-6",
        "content": list(content),
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {"input_tokens": 11, "output_tokens": 5},
    }


async def test_anthropic_orders_tool_results_before_text() -> None:
    server = AnthropicServer(anthropic_message({"type": "text", "text": "Done"}))
    response = await server.adapter().complete_turn(turn(messages=TWO_CALLS, tools=[TOOL]))
    assert (response.text, response.stop_reason) == ("Done", "end_turn")
    _, assistant, user = server.bodies[0]["messages"]
    assert [b["type"] for b in assistant["content"]] == ["text", "tool_use", "tool_use"]
    # Both results and the next question share the one user turn that follows, results first.
    assert user["role"] == "user"
    assert [b["type"] for b in user["content"]] == ["tool_result", "tool_result", "text"]
    assert [b["tool_use_id"] for b in user["content"][:2]] == ["a", "b"]
    assert "is_error" not in user["content"][0]
    assert user["content"][1]["is_error"] is True


async def test_anthropic_replays_provider_blocks_verbatim() -> None:
    blocks = [
        {"type": "thinking", "thinking": "", "signature": "sig=="},
        {"type": "text", "text": "Let me look."},
        {"type": "tool_use", "id": "t1", "name": "look", "input": {"q": 1}},
    ]
    server = AnthropicServer(
        anthropic_message(*blocks, stop="tool_use"),
        anthropic_message({"type": "text", "text": "Found it"}),
    )
    adapter = server.adapter()
    first = await adapter.complete_turn(turn(tools=[TOOL]))
    assert first.stop_reason == "tool_use"
    assert first.tool_calls == [ToolCall(id="t1", name="look", arguments={"q": 1})]
    history = [
        *turn().messages,
        ChatMessage(
            role="assistant",
            text=first.text,
            tool_calls=first.tool_calls,
            provider_blocks=first.provider_blocks,
        ),
        ChatMessage(role="tool", tool_results=[ToolResult(call_id="t1", name="look", content="x")]),
    ]
    await adapter.complete_turn(turn(messages=history, tools=[TOOL], tool_choice="none"))
    body = server.bodies[1]
    assert body["system"] == "Be brief."
    assert body["messages"][1]["content"] == blocks
    assert body["tool_choice"] == {"type": "none"}
    assert body["tools"]


async def test_anthropic_thinking_is_never_explicitly_disabled() -> None:
    done = anthropic_message({"type": "text", "text": "ok"})
    server = AnthropicServer(done, done)
    adapter = server.adapter()
    await adapter.complete_turn(turn(enable_thinking=False))
    await adapter.complete_turn(turn(enable_thinking=True))
    off, on = server.bodies
    assert "thinking" not in off
    assert off["output_config"] == {"effort": "low"}
    assert on["thinking"] == {"type": "adaptive"}
    assert "temperature" not in on


async def test_anthropic_refusals_and_errors() -> None:
    error = {"type": "error", "error": {"type": "authentication_error", "message": "bad key"}}
    server = AnthropicServer(anthropic_message(stop="refusal"), httpx2.Response(401, json=error))
    adapter = server.adapter()
    assert (await adapter.complete_turn(turn())).stop_reason == "refusal"
    assert (await adapter.complete_turn(turn())).error == "Anthropic rejected the API key"
    keyless = AnthropicAPIAdapter(api_key=None)
    assert "ANTHROPIC_API_KEY" in ((await keyless.complete_turn(turn())).error or "")
    assert (await keyless.health()).ok is False


def anthropic_stream(*events: dict[str, Any]) -> httpx2.Response:
    text = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
    return httpx2.Response(200, headers=EVENT_STREAM, content=text.encode())


def block(index: int, start: dict[str, Any], *deltas: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"type": "content_block_start", "index": index, "content_block": start},
        *({"type": "content_block_delta", "index": index, "delta": d} for d in deltas),
        {"type": "content_block_stop", "index": index},
    ]


def text_block(index: int, *pieces: str) -> list[dict[str, Any]]:
    deltas = ({"type": "text_delta", "text": piece} for piece in pieces)
    return block(index, {"type": "text", "text": ""}, *deltas)


OPENING = {"type": "message_start", "message": {**anthropic_message(), "stop_reason": None}}


def closing(stop: str) -> list[dict[str, Any]]:
    changes = {"stop_reason": stop, "stop_sequence": None}
    return [
        {"type": "message_delta", "delta": changes, "usage": {"output_tokens": 9}},
        {"type": "message_stop"},
    ]


async def test_anthropic_streams_text_and_calls() -> None:
    thinking = block(
        0,
        {"type": "thinking", "thinking": "", "signature": ""},
        {"type": "thinking_delta", "thinking": "Hmm"},
        {"type": "signature_delta", "signature": "sig=="},
    )
    call = block(
        2,
        {"type": "tool_use", "id": "t1", "name": "look", "input": {}},
        {"type": "input_json_delta", "partial_json": '{"q"'},
        {"type": "input_json_delta", "partial_json": ": 1}"},
    )
    server = AnthropicServer(
        anthropic_stream(
            OPENING, *thinking, *text_block(1, "Let me", " look."), *call, *closing("tool_use")
        ),
        anthropic_stream(OPENING, *text_block(0, "Found it"), *closing("end_turn")),
    )
    adapter = server.adapter()
    shown, first = await streamed(adapter, turn(tools=[TOOL], enable_thinking=True))
    assert shown == ["Let me", " look."]
    assert (first.text, first.stop_reason) == ("Let me look.", "tool_use")
    assert first.tool_calls == [ToolCall(id="t1", name="look", arguments={"q": 1})]
    assert first.usage.output_tokens == 9
    # What is replayed has to be what the API itself sent, signature and all.
    assert first.provider_blocks == [
        {"type": "thinking", "thinking": "Hmm", "signature": "sig=="},
        {"type": "text", "text": "Let me look."},
        {"type": "tool_use", "id": "t1", "name": "look", "input": {"q": 1}},
    ]
    assert (server.bodies[0]["stream"], server.bodies[0]["system"]) == (True, "Be brief.")
    assert server.bodies[0]["thinking"] == {"type": "adaptive"}
    assert (await streamed(adapter, turn()))[1].text == "Found it"


async def test_anthropic_broken_streams_are_reported_not_raised() -> None:
    denied = {"type": "error", "error": {"type": "authentication_error", "message": "bad key"}}
    overloaded = {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}
    server = AnthropicServer(
        httpx2.Response(401, json=denied),
        anthropic_stream(OPENING, *text_block(0, "Hi"), overloaded),
        anthropic_stream(OPENING, *text_block(0, "Hi")),
        anthropic_stream(),
    )
    adapter = server.adapter()
    for error in ("rejected the API key", "Overloaded", "halfway", "halfway"):
        _, response = await streamed(adapter, turn())
        assert (response.stop_reason, response.text) == ("error", "")
        assert error in (response.error or "")
    keyless, response = await streamed(AnthropicAPIAdapter(api_key=None), turn())
    assert (keyless, "ANTHROPIC_API_KEY" in (response.error or "")) == ([], True)


# ------------------------------------------------------------------------------- keys


def test_keys_only_go_to_the_service_they_belong_to(
    tmp_path: Path, make_settings: Callable[..., Settings], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LLM_BASE_URL", "http://gpu-box:8888/v1")
    monkeypatch.setenv("LLM_API_KEY", "local-key")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-key")
    workspace = open_workspace(tmp_path / "w.db")
    registry = ProviderRegistry(workspace, make_settings())
    workspace.close()
    assert registry._key_for("http://gpu-box:8888/v1") == "local-key"
    assert registry._key_for("https://api.openai.com/v1") == "openai-key"
    assert registry._key_for("https://api.anthropic.com") == "anthropic-key"
    for other in (
        "https://evil.example/v1",
        "http://api.openai.com/v1",
        "https://api.openai.com.evil.example",
        "http://gpu-box:9999/v1",
    ):
        assert registry._key_for(other) is None


@pytest.mark.parametrize(
    ("desktop", "contacted", "keyed"),
    [
        ({}, "http://a:8888/v1", True),
        ({"DESKTOP_LLM_URL": "http://a:8888/v1"}, "http://a:8888/v1", True),
        ({"DESKTOP_LLM_URL": "http://b:8888/v1"}, "http://b:8888/v1", False),
        ({"DESKTOP_LLM_URL": "http://a:9999/v1"}, "http://a:9999/v1", False),
        ({"DESKTOP_LLM_URL": "", "DESKTOP_LLM_DISABLED": "1"}, None, False),
        ({"DESKTOP_LLM_URL": "http://b:8888/v1", "DESKTOP_LLM_DISABLED": "1"}, None, False),
    ],
)
def test_the_desktop_apps_server_does_not_inherit_the_key(
    tmp_path: Path,
    make_settings: Callable[..., Settings],
    monkeypatch: pytest.MonkeyPatch,
    desktop: dict[str, str],
    contacted: str | None,
    keyed: bool,
) -> None:
    monkeypatch.setenv("LLM_BASE_URL", "http://a:8888/v1")
    monkeypatch.setenv("LLM_API_KEY", "key-of-a")
    for name, value in desktop.items():
        monkeypatch.setenv(f"RS3WB_{name}", value)
    workspace = open_workspace(tmp_path / "w.db")
    try:
        registry = ProviderRegistry(workspace, make_settings())
        default = registry.profile()
        assert (default.id, default.base_url) == ("env" if contacted else "off", contacted)
        assert registry._key_for(contacted or "http://b:8888/v1") == ("key-of-a" if keyed else None)
        # A saved profile may still name the key's own server, and use the key there.
        assert registry._key_for("http://a:8888/v1") == "key-of-a"
        registry.destinations.require("http://a:8888/v1")
        if contacted is None:
            assert isinstance(registry.adapter(registry.make_default("env")), NullLLMAdapter)
            with pytest.raises(ForbiddenError, match="No model server"):
                registry.adapter(ProfileDraft(name="No address", adapter_type="openai_compat"))
    finally:
        workspace.close()


def test_a_key_without_a_server_is_not_for_whatever_the_desktop_app_uses(
    tmp_path: Path, make_settings: Callable[..., Settings], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LLM_API_KEY", "whose")
    default = "http://127.0.0.1:8888/v1"
    workspace = open_workspace(tmp_path / "w.db")
    try:
        # Without the app, the documented default address is the one it goes with.
        assert ProviderRegistry(workspace, make_settings())._key_for(default) == "whose"
        settings = make_settings(desktop_llm_url=default)
        assert ProviderRegistry(workspace, settings)._key_for(default) is None
    finally:
        workspace.close()
