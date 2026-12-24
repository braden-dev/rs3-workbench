"""The step shape shared by guide parsers, run snapshots and reconciliation."""

import re
from hashlib import sha256
from typing import Any

from pydantic import BaseModel, Field


class DialogueChoice(BaseModel):
    """One entry of a chat sequence; ``option`` is the number key, when the guide gives one."""

    option: int | None = None
    text: str


class ItemNeed(BaseModel):
    name: str
    quantity: int = 1
    text: str
    # Other pages the same line mentions: alternatives, or parts of a set.
    related: list[str] = Field(default_factory=list)
    # False for prose such as "combat equipment" or "3 backpack spaces".
    is_entity: bool = True


class StepDraft(BaseModel):
    section: str = ""
    title: str
    detail: dict[str, Any] = Field(default_factory=dict)

    @property
    def fingerprint(self) -> str:
        return step_fingerprint(self.section, self.title)


def step_fingerprint(section: str, title: str) -> str:
    """Identity of a step's *wording*, insensitive to case, spacing and punctuation.

    Dialogue and links are left out on purpose: correcting a chat option in the guide should
    not make the workbench forget that the step was already done.
    """

    def normalise(text: str) -> str:
        return " ".join(re.findall(r"\w+", text.casefold()))

    return sha256(f"{normalise(section)}\x1f{normalise(title)}".encode()).hexdigest()[:16]
