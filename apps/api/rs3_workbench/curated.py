"""What ``docs/`` holds: teleports, gathering sources and the places that not everybody can get
into, all kept by hand, and the wiki's maps."""

import json
import logging
import sqlite3
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from rs3_workbench.core.maps import Coords, GameMaps
from rs3_workbench.core.skills import SKILLS, canonical_skill
from rs3_workbench.db.connection import Database
from rs3_workbench.db.knowledge import add_alias, add_entity, normalise_name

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


class SkillingUnlock(BaseModel):
    model_config = ConfigDict(extra="forbid")

    skill: str
    title: str
    wiki_page: str
    why: str
    level_req: int | None = Field(default=None, ge=1)
    # Levels in other skills are checked too, e.g. Construction for the player-owned farm.
    skills: dict[str, int] = Field(default_factory=dict)
    quest_req: list[str] = Field(default_factory=list)
    other_req: list[str] = Field(default_factory=list)
    unlock_key: str | None = Field(default=None, pattern=r"^skilling:[a-z0-9]+(-[a-z0-9]+)*$")
    members_only: bool = False
    ironman_priority: bool = False

    @model_validator(mode="after")
    def _validate_unlock(self) -> "SkillingUnlock":
        if bool(self.other_req) != bool(self.unlock_key):
            raise ValueError(f"Pair other_req with an unlock_key in {self.title}")
        if self.skill not in SKILLS or not self.skills.keys() <= set(SKILLS):
            raise ValueError(f"Unknown skill in {self.title}")
        return self


def load_skilling_unlocks(docs_dir: Path) -> list[SkillingUnlock]:
    path = docs_dir / "skilling_unlocks.yaml"
    if not path.exists():
        log.warning("%s not found; skilling milestones will be empty", path)
        return []
    return [SkillingUnlock.model_validate(entry) for entry in _read(path)["unlocks"]]


def load_known_unlock_keys(
    docs_dir: Path, skilling_unlocks: Iterable[SkillingUnlock] = ()
) -> frozenset[str]:
    """Every manual unlock key defined in ``teleports.yaml`` and ``skilling_unlocks.yaml``."""
    keys: set[str] = {unlock.unlock_key for unlock in skilling_unlocks if unlock.unlock_key}
    teleports_path = docs_dir / "teleports.yaml"
    if teleports_path.exists():
        for teleport in read_teleports(teleports_path):
            for req in teleport.unlock_requirements:
                if req.manual:
                    keys.add(req.manual)
    return frozenset(keys)


class RegionGate(BaseModel):
    """What it takes to get into a place; see the header of docs/region_gates.yaml."""

    model_config = ConfigDict(extra="forbid")

    region: str
    aliases: list[str] = Field(default_factory=list)
    quests: list[str] = Field(default_factory=list)
    partial: bool = False
    in_progress: str = ""
    or_quests: list[str] = Field(default_factory=list)
    skills: list[GatherSkill] = Field(default_factory=list)
    members: bool
    league_region: str | None = None
    is_wilderness: bool = False
    reason: str

    @model_validator(mode="after")
    def _is_checkable(self) -> "RegionGate":
        if unknown := [s.name for s in self.skills if canonical_skill(s.name) != s.name]:
            raise ValueError(f"'{self.region}' asks for unknown skills {unknown}")
        if not self.quests and (self.partial or self.in_progress or self.or_quests):
            raise ValueError(f"'{self.region}' has no quest that could be in progress")
        return self

    @property
    def keys(self) -> list[str]:
        return list(dict.fromkeys(map(normalise_name, (self.region, *self.aliases))))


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


def read_region_gates(path: Path) -> list[RegionGate]:
    gates = [RegionGate.model_validate(entry) for entry in _read(path).get("gates") or []]
    keys = [key for gate in gates for key in gate.keys]
    if duplicates := {key for key in keys if keys.count(key) > 1}:
        raise ValueError(f"{path.name}: listed more than once {sorted(duplicates)}")
    return gates


def _read(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text("utf-8")) or {}


def publish_curated(
    conn: sqlite3.Connection,
    teleports: list[Teleport],
    gather_sources: list[GatherSource],
    region_gates: Iterable[RegionGate] = (),
) -> None:
    conn.execute("DELETE FROM region_gates")
    conn.executemany(
        "INSERT INTO region_gates (region_key, payload_json) VALUES (?, ?)",
        [(key, gate.model_dump_json()) for gate in region_gates for key in gate.keys],
    )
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

    def read[T](name: str, reader: Callable[[Path], list[T]]) -> list[T]:
        path = docs_dir / name
        if path.exists():
            return reader(path)
        log.warning("%s not found; that curated data will be empty", path)
        return []

    teleports = read("teleports.yaml", read_teleports)
    gathering = read("gathering.yaml", read_gather_sources)
    gates = read("region_gates.yaml", read_region_gates)
    with knowledge.write() as conn:
        publish_curated(conn, teleports, gathering, gates)
