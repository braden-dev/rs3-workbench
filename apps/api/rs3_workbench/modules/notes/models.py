"""The same validated drafts cross the HTTP, model and transaction boundaries."""

import re
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, Field, StrictBool, model_validator

from rs3_workbench.core.skills import canonical_skill
from rs3_workbench.core.view import View
from rs3_workbench.llm.tool_registry import ToolArgs
from rs3_workbench.modules.skilling.experience import thresholds


def clean(value: str) -> str:
    if "\0" in value or len(value.encode("utf-8")) > 102400:
        raise ValueError("Use valid text up to 100 KB without NUL characters")
    return value


Text = Annotated[str, AfterValidator(clean)]
Key = Annotated[Text, Field(min_length=1, max_length=200, pattern=r"\S")]
Label = Annotated[Text, Field(min_length=1, max_length=500, pattern=r"\S")]
Version = Annotated[int, Field(strict=True, ge=1)]
Kind = Literal["quest", "skill", "item", "note", "wiki", "place", "text"]
Level = Annotated[int, Field(strict=True, ge=1, le=150)]
XP = Annotated[int, Field(strict=True, ge=1, le=200000000)]


class StepDraft(ToolArgs):
    kind: Kind
    label: Label
    target_key: Text = Field("", max_length=200)
    target_level: Level | None = None
    target_xp: XP | None = None
    wishlist_item_id: Key | None = None
    checked: StrictBool = False

    @model_validator(mode="after")
    def validate_target(self) -> Self:
        self.target_key = self.target_key.strip()
        if self.kind != "text" and not self.target_key:
            raise ValueError("Choose a link target")
        if self.kind == "skill":
            skill = canonical_skill(self.target_key)
            if not skill or (self.target_xp is None) == (self.target_level is None):
                raise ValueError("Choose a skill and one level or XP target")
            if self.target_level and self.target_level > len(thresholds(skill)):
                raise ValueError("That level is too high")
            self.target_key = skill
        elif self.target_level or self.target_xp:
            raise ValueError("Only skills have training targets")
        if self.kind != "item" and self.wishlist_item_id:
            raise ValueError("Only items can link to a wishlist")
        if self.kind == "item" and len(self.target_key) > 120:
            raise ValueError("Use an item name up to 120 characters")
        return self


MAX_STEPS = 200
Steps = Annotated[list[StepDraft], Field(max_length=MAX_STEPS)]


class NoteDraft(ToolArgs):
    title: Key
    body_md: Text = ""
    pinned: StrictBool = False
    steps: Steps = Field(default_factory=list)


class Versioned(ToolArgs):
    expected_version: Version


class NotePatch(Versioned):
    title: Key | None = None
    body_md: Text | None = None
    pinned: StrictBool | None = None
    archived: StrictBool | None = None


class AddStep(StepDraft, Versioned):
    pass


class ChangeStep(Versioned):
    checked: StrictBool | None = None
    label: Label | None = None
    target_key: Key | None = None
    kind: Kind | None = None
    target_level: Level | None = None
    target_xp: XP | None = None
    wishlist_item_id: Key | None = None
    add_to_wishlist: StrictBool = False


class Reorder(Versioned):
    step_ids: list[Key] = Field(max_length=MAX_STEPS)


class Generate(ToolArgs):
    kind: Literal["quest", "milestone"]
    target_key: Key
    skill: Key | None = None


class Target(View):
    kind: Kind
    target_key: str
    label: str


class LiveLink(Target):
    status: Literal["completed", "ready", "locked", "in_progress", "unknown", "manual"] = "manual"
    reasons: list[str] = Field(default_factory=list)
    current_level: int | None = None
    current_xp: float | None = None
    remaining_xp: float | None = None
    percent: float | None = None
    guide_done: int | None = None
    guide_total: int | None = None
    manual: bool = False


class LiveStep(LiveLink):
    id: str
    position: int
    checked: bool
    target_level: int | None
    target_xp: int | None
    wishlist_item_id: str | None


class Reference(View):
    id: str
    title: str


class Summary(Reference):
    account_id: str
    pinned: bool
    archived: bool
    created_at: str
    updated_at: str
    version: int
    done_count: int
    total_count: int
    unknown_count: int
    do_next: LiveStep | None
    backlink_count: int


class InlineLink(LiveLink):
    # Original Markdown token, independent of canonical page names and renamed notes.
    token: str


class Note(Summary):
    body_md: str
    steps: list[LiveStep]
    links: list[InlineLink]
    backlinks: list[Reference]


LINK = re.compile(
    r"\[\[(quest|skill|item|note|wiki|place):([^\[\]|\n]{1,200})(?:\|([^\[\]|\n]{1,500}))?\]\]"
)


def inline(body: str) -> list[tuple[str, Target]]:
    return [
        (match[0], Target(kind=match[1], target_key=key, label=match[3] or key))
        for match in LINK.finditer(body)
        if (key := match[2].strip())
    ]
