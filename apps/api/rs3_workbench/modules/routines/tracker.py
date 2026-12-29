"""Daily and weekly checklists, counted per character and per UTC reset."""

import sqlite3
from dataclasses import astuple, dataclass
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator

from rs3_workbench.adapters.wiki_html import page_title
from rs3_workbench.clock import Clock, iso, utcnow
from rs3_workbench.core.accounts import AccountContext
from rs3_workbench.db.connection import Database
from rs3_workbench.errors import NotFoundError, StaleVersionError, ValidationFailedError
from rs3_workbench.modules.routines.schedules import Cadence, next_reset, reset_key


@dataclass(frozen=True)
class _BuiltIn:
    id: str
    title: str
    cadence: Cadence
    target_count: int = 1
    is_members: bool = True
    allows_ironman: bool = True
    requirement: str = ""
    note: str = ""
    wiki_page: str = ""

    def __post_init__(self) -> None:
        if not self.wiki_page:
            object.__setattr__(self, "wiki_page", self.title)


# Checked against the wiki in December 2026, after the Dailyscape Overhaul of 16 March 2026.
BUILT_INS = (
    _BuiltIn("daily-challenge", "Daily Challenge", "daily", is_members=False),
    _BuiltIn(
        "sinkholes", "Sinkholes", "daily", 2, note="Every hour at half past", wiki_page="Sinkhole"
    ),
    _BuiltIn("big-chinchompa", "Big Chinchompa", "daily", 2, note="Every hour at half past"),
    _BuiltIn(
        "supply-run",
        "Supply Run",
        "daily",
        allows_ironman=False,
        note="00:05 and 12:05 UTC",
        wiki_page="Supply run",
    ),
    _BuiltIn("arc-contracts", "Arc contracts", "daily", requirement="Impressing the Locals"),
    _BuiltIn(
        "soul-obelisks",
        "Soul obelisks",
        "daily",
        requirement="The Jack of Spades",
        wiki_page="Soul obelisk (Menaphos)",
    ),
    _BuiltIn("nemi-forest", "Nemi Forest", "daily"),
    _BuiltIn(
        "gielinor-bounties", "Heart of Gielinor bounties", "daily", wiki_page="Heart of Gielinor"
    ),
    _BuiltIn("penguins", "Penguin Hide and Seek", "weekly"),
    _BuiltIn("tears-of-guthix", "Tears of Guthix", "weekly", requirement="Tears of Guthix"),
    _BuiltIn("agoroth", "Agoroth", "weekly", 2, requirement="A Shadow over Ashdale"),
    _BuiltIn("herby-werby", "Herby Werby", "weekly"),
    _BuiltIn("meg", "Meg", "weekly"),
    _BuiltIn("big-top", "Balthazar Beauregard's Big Top Bonanza", "weekly"),
    _BuiltIn("familiarisation", "Familiarisation", "weekly"),
    _BuiltIn(
        "jadinkos",
        "Herblore Habitat jadinkos",
        "weekly",
        requirement="81 Hunter",
        wiki_page="Herblore Habitat",
    ),
    _BuiltIn("wisps-of-the-grove", "Wisps of the Grove", "weekly"),
    _BuiltIn("skeletal-horror", "Skeletal Horror", "weekly"),
    _BuiltIn("rush-of-blood", "Rush of Blood", "weekly", requirement="Plague's End and 85 Slayer"),
    _BuiltIn("memory-of-nomad", "Memory of Nomad", "weekly"),
)


class Routine(BaseModel):
    id: str
    title: str
    cadence: Cadence
    target_count: int
    count: int
    is_custom: bool
    requirement: str
    note: str
    wiki_page: str


class RoutineBoard(BaseModel):
    cadence: Cadence
    # Sent back with every change, so a tap just after reset can't land on the new day.
    reset_key: str
    resets_at: str
    routines: list[Routine]


class RoutineDraft(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    cadence: Cadence
    target_count: int = Field(1, ge=1, le=100)
    note: str = Field("", max_length=300)
    wiki_page: str = Field("", max_length=200)

    @field_validator("title", "note")
    @classmethod
    def valid_utf8(cls, value: str) -> str:
        try:
            value.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ValueError("Text must be valid UTF-8") from exc
        return value

    @field_validator("title")
    @classmethod
    def non_blank_title(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Title cannot be blank")
        return cleaned

    @field_validator("wiki_page")
    @classmethod
    def normalise_page(cls, value: str) -> str:
        return page_title(value) if value.strip() else ""


class RoutineTracker:
    def __init__(self, workspace: Database, clock: Clock = utcnow) -> None:
        self._db = workspace
        self._clock = clock

    def publish_built_ins(self) -> None:
        """Bring the shared definitions up to date, dropping any the game no longer has."""
        with self._db.write() as conn:
            for order, routine in enumerate(BUILT_INS):
                conn.execute(
                    "INSERT INTO routine_definitions (id, title, cadence, target_count,"
                    " is_members, allows_ironman, requirement, note, wiki_page, sort_order)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                    " ON CONFLICT (id) DO UPDATE SET title = excluded.title,"
                    " cadence = excluded.cadence, target_count = excluded.target_count,"
                    " is_members = excluded.is_members, allows_ironman = excluded.allows_ironman,"
                    " requirement = excluded.requirement, note = excluded.note,"
                    " wiki_page = excluded.wiki_page, sort_order = excluded.sort_order",
                    (*astuple(routine), order),
                )
            marks = ", ".join("?" for _ in BUILT_INS)
            conn.execute(
                f"DELETE FROM routine_definitions WHERE account_id IS NULL AND id NOT IN ({marks})",
                [routine.id for routine in BUILT_INS],
            )

    def boards(self, ctx: AccountContext) -> list[RoutineBoard]:
        now = self._clock()
        boards = []
        with self._db.read() as conn:
            for cadence in ("daily", "weekly"):
                key = reset_key(cadence, now)
                rows = conn.execute(
                    f"{_SELECT} AND d.cadence = ? ORDER BY d.account_id IS NOT NULL,"
                    " d.sort_order, d.title",
                    (*_scope(ctx, key), cadence),
                )
                boards.append(
                    RoutineBoard(
                        cadence=cadence,
                        reset_key=key,
                        resets_at=iso(next_reset(cadence, now)),
                        routines=[Routine(**dict(row)) for row in rows],
                    )
                )
        return boards

    def set_count(self, ctx: AccountContext, routine_id: str, count: int, key: str) -> Routine:
        now = self._clock()
        with self._db.write() as conn:
            routine = _get(conn, ctx, routine_id, key)
            if key != reset_key(routine.cadence, now):
                raise StaleVersionError("The game has reset since this list was loaded")
            if not 0 <= count <= routine.target_count:
                raise ValidationFailedError(f"Choose between 0 and {routine.target_count}")
            conn.execute(
                "INSERT INTO routine_completions (routine_id, account_id, reset_key, count,"
                " updated_at) VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT (routine_id, account_id, reset_key)"
                " DO UPDATE SET count = excluded.count, updated_at = excluded.updated_at",
                (routine_id, ctx.account.id, key, count, iso(now)),
            )
            return _get(conn, ctx, routine_id, key)

    def add_custom(self, ctx: AccountContext, draft: RoutineDraft) -> Routine:
        routine_id = str(uuid4())
        with self._db.write() as conn:
            conn.execute(
                "INSERT INTO routine_definitions (id, account_id, title, cadence, target_count,"
                " is_members, note, wiki_page) VALUES (?, ?, ?, ?, ?, 0, ?, ?)",
                (
                    routine_id,
                    ctx.account.id,
                    draft.title.strip(),
                    draft.cadence,
                    draft.target_count,
                    draft.note.strip(),
                    draft.wiki_page,
                ),
            )
            return _get(conn, ctx, routine_id, reset_key(draft.cadence, self._clock()))

    def delete_custom(self, ctx: AccountContext, routine_id: str) -> None:
        with self._db.write() as conn:
            deleted = conn.execute(
                "DELETE FROM routine_definitions WHERE id = ? AND account_id = ?",
                (routine_id, ctx.account.id),
            ).rowcount
            if not deleted:
                raise NotFoundError("Unknown custom routine", routine_id=routine_id)


_SELECT = """
SELECT d.id, d.title, d.cadence, d.target_count, d.requirement, d.note, d.wiki_page,
       d.account_id IS NOT NULL AS is_custom,
       min(coalesce(c.count, 0), d.target_count) AS count
FROM routine_definitions d
LEFT JOIN routine_completions c
       ON c.routine_id = d.id AND c.account_id = ? AND c.reset_key = ?
WHERE (d.account_id IS NULL OR d.account_id = ?)
  AND (? OR NOT d.is_members) AND (d.allows_ironman OR NOT ?)
"""


def _scope(ctx: AccountContext, key: str) -> tuple[str | bool, ...]:
    policy = ctx.policy
    return (ctx.account.id, key, ctx.account.id, policy.is_members, policy.is_ironman)


def _get(conn: sqlite3.Connection, ctx: AccountContext, routine_id: str, key: str) -> Routine:
    row = conn.execute(f"{_SELECT} AND d.id = ?", (*_scope(ctx, key), routine_id)).fetchone()
    if row is None:
        raise NotFoundError("Unknown routine", routine_id=routine_id)
    return Routine(**dict(row))
