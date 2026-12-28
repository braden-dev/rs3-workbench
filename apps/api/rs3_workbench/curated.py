"""What ``docs/`` holds: teleports and gathering sources, kept by hand, and the wiki's maps."""

import json
import logging
import sqlite3
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from rs3_workbench.core.maps import Coords, GameMaps
from rs3_workbench.core.skills import canonical_skill
from rs3_workbench.db.connection import Database
from rs3_workbench.db.knowledge import add_alias, add_entity

log = logging.getLogger(__name__)
SOURCE = "curated"


class UnlockRequirement(BaseModel):
    """Exactly one of the four kinds; see the header of docs/teleports.yaml."""

    model_config = ConfigDict(extra="forbid")

    quest: str | None = None
    quest_started: str | None = None
    skill: str | None = None
    level: int | None = None
    manual: str | None = None
    label: str | None = None

    @model_validator(mode="after")
    def _one_kind(self) -> "UnlockRequirement":
        kinds = [self.quest, self.quest_started, self.skill, self.manual]
        if sum(kind is not None for kind in kinds) != 1:
            raise ValueError("needs exactly one of quest, quest_started, skill, manual")
        if self.skill and (self.level is None or canonical_skill(self.skill) is None):
            raise ValueError(f"'{self.skill}' needs a known skill name and a level")
        if self.manual and not self.label:
            raise ValueError(f"'{self.manual}' needs a label to show the player")
        return self


class Teleport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    kind: Literal[
        "lodestone",
        "enchanted_jewellery",
        "achievement_reward",
        "quest_or_reward_item",
        "spell",
        "network",
    ]
    page: str
    destination: str
    is_members: bool
    areas: list[str] = Field(min_length=1)
    tags: list[str] = Field(default_factory=list)
    aliases: list[str] = Field(default_factory=list)
    unlock_requirements: list[UnlockRequirement]
    notes: str = ""
    # None where that differs from time to time, or isn't on record.
    coords: Coords | None = None
    is_unlimited: bool = False

    @property
    def is_free(self) -> bool:
        """Whether it can be used again and again, without charges, runes or a daily limit."""
        return self.is_unlimited or self.kind == "lodestone"


class GatherSkill(BaseModel):
    name: str
    level: int


class GatherSource(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item: str
    title: str
    page: str
    is_members: bool
    skills: list[GatherSkill]
    tools: list[str] = Field(default_factory=list)
    # Where to find it, the handiest places first.
    locations: list[str] = Field(default_factory=list)
    note: str = ""


def read_teleports(path: Path) -> list[Teleport]:
    data = _read(path)
    entries = [
        Teleport.model_validate(entry)
        for section in ("lodestones", "teleports")
        for entry in data.get(section) or []
    ]
    ids = [entry.id for entry in entries]
    if duplicates := {i for i in ids if ids.count(i) > 1}:
        raise ValueError(f"{path.name}: duplicate ids {sorted(duplicates)}")
    return entries


def read_gather_sources(path: Path) -> list[GatherSource]:
    return [GatherSource.model_validate(entry) for entry in _read(path).get("sources") or []]


def _read(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text("utf-8")) or {}


def publish_curated(
    conn: sqlite3.Connection, teleports: list[Teleport], gather_sources: list[GatherSource]
) -> None:
    conn.execute("DELETE FROM teleports")
    conn.execute("DELETE FROM gather_sources")
    conn.execute("DELETE FROM entities WHERE source = ?", (SOURCE,))
    conn.execute("DELETE FROM entity_aliases WHERE source = ?", (SOURCE,))
    for order, teleport in enumerate(teleports):
        conn.execute(
            "INSERT INTO teleports (id, sort_order, payload_json) VALUES (?, ?, ?)",
            (teleport.id, order, teleport.model_dump_json()),
        )
        add_entity(
            conn,
            kind="teleport",
            page_name=teleport.name,
            name=teleport.name,
            body=" ".join([teleport.destination, *teleport.areas, *teleport.tags]),
            source=SOURCE,
        )
        for alias in teleport.aliases:
            add_alias(conn, alias, teleport.name, SOURCE)
    for source in gather_sources:
        conn.execute(
            "INSERT INTO gather_sources (item_name, payload_json) VALUES (?, ?)",
            (source.item, json.dumps(source.model_dump(), ensure_ascii=False)),
        )


def load_maps(docs_dir: Path) -> GameMaps:
    path = docs_dir / "maps.json"
    if not path.exists():
        log.warning("%s not found; maps will go by their numbers", path)
        return GameMaps()
    return GameMaps.read(path)


def load_curated(knowledge: Database, docs_dir: Path) -> None:
    """Publish the YAML at startup. Missing files are survivable; malformed ones are not."""
    paths = docs_dir / "teleports.yaml", docs_dir / "gathering.yaml"
    for path in paths:
        if not path.exists():
            log.warning("%s not found; that curated data will be empty", path)
    teleports = read_teleports(paths[0]) if paths[0].exists() else []
    gathering = read_gather_sources(paths[1]) if paths[1].exists() else []
    with knowledge.write() as conn:
        publish_curated(conn, teleports, gathering)
