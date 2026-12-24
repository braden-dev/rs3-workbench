"""What an activity module plugs into: routes, AI tools and World Pulse cards."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from fastapi import APIRouter
from pydantic import BaseModel

from rs3_workbench.core.accounts import AccountContext
from rs3_workbench.llm.tool_registry import ToolRegistry

PulseState = Literal["live", "countdown", "on_demand", "retired", "unavailable"]


@dataclass(frozen=True)
class RequestContext:
    account: AccountContext
    now: datetime


class PulseCard(BaseModel):
    id: str
    title: str
    state: PulseState
    value: str = ""
    detail: str = ""
    # When the shown value changes, for clients that count down on their own.
    changes_at: str | None = None
    url: str | None = None


class ActivityModule(Protocol):
    module_id: str
    display_name: str
    description: str

    def register_routes(self, router: APIRouter) -> None: ...

    def register_tools(self, registry: ToolRegistry) -> None: ...

    async def refresh(self) -> None:
        """Bring cached live data up to date before cards are read. Must not raise when an
        upstream is down: old data, marked as such, is better than no page."""
        ...

    def get_pulse_cards(self, ctx: RequestContext) -> list[PulseCard]: ...
