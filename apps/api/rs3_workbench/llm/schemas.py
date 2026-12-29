"""Provider-neutral conversation types. Adapters translate these to and from the wire."""

from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, Field

AdapterType = Literal["openai_compat", "anthropic", "cli_subscription", "null"]
StopReason = Literal["end_turn", "tool_use", "max_tokens", "refusal", "error"]


class ToolSpec(BaseModel):
    name: str
    description: str
    # JSON Schema for the arguments object.
    parameters: dict[str, Any]


class ToolCall(BaseModel):
    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    # Set when the model produced arguments that aren't a JSON object. The call must still be
    # answered, with an error, or the provider will reject the conversation.
    parse_error: str | None = None


class ToolResult(BaseModel):
    call_id: str
    name: str
    content: str
    is_error: bool = False


class ChatMessage(BaseModel):
    """One message. ``tool_calls`` belong to assistants and ``tool_results`` to tools."""

    role: Literal["system", "user", "assistant", "tool"]
    text: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_results: list[ToolResult] = Field(default_factory=list)
    # The provider's own blocks for an assistant turn, replayed verbatim to that provider.
    # Block order, and signed reasoning blocks in particular, can't be rebuilt from the above.
    provider_blocks: list[dict[str, Any]] | None = None


class TurnRequest(BaseModel):
    messages: list[ChatMessage]
    tools: list[ToolSpec] = Field(default_factory=list)
    # "none" keeps the tools declared (history may mention them) but forbids another call.
    tool_choice: Literal["auto", "none"] = "auto"
    model: str
    enable_thinking: bool = False
    deadline_s: float = 60.0
    max_output_tokens: int = 4096
    # True only for a loopback client; gates adapters that use the owner's personal login.
    is_local_request: bool = False
    # Whether the character is in a group, so that the facts and the answer aren't one person's
    # own. Those adapters refuse unless this is known to be False.
    is_shared_context: bool = True


class Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0


class TurnResponse(BaseModel):
    text: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    stop_reason: StopReason = "end_turn"
    error: str | None = None
    usage: Usage = Field(default_factory=Usage)
    provider_blocks: list[dict[str, Any]] | None = None

    @classmethod
    def failure(cls, message: str) -> "TurnResponse":
        return cls(stop_reason="error", error=message)


class ModelInfo(BaseModel):
    id: str
    display_name: str = ""


class ProviderHealth(BaseModel):
    ok: bool
    detail: str = ""


ProposalType = Literal[
    "add_wishlist_item",
    "push_detour",
    "add_pin",
    "set_step_checked",
    "launch_quest",
    "create_note",
    "add_to_note",
    "rewrite_note",
]


def _proposal_id(value: str) -> str:
    value.encode("utf-8")  # SQLite TEXT cannot bind lone surrogates.
    return value


ProposalId = Annotated[str, AfterValidator(_proposal_id)]


class ActionProposal(BaseModel):
    """A change the model suggests. Nothing happens until the player applies it."""

    id: ProposalId
    proposal_type: ProposalType
    payload: dict[str, Any]
    summary: str
    account_id: str
    # Version of the run the proposal was made against; None when it touches no run.
    expected_version: int | None = None
