"""Accounts, optional groups, and the ownership rules built on them."""

import json
import re
import sqlite3
from collections.abc import Callable
from datetime import datetime
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from rs3_workbench.adapters.jagex_platform import PlayerData, QuestProgress, SkillLevel
from rs3_workbench.clock import Clock, iso, utcnow
from rs3_workbench.core.policy import AccountMode, AccountPolicy, Group, GroupMode, can_join
from rs3_workbench.core.skills import canonical_skill
from rs3_workbench.db.connection import Database
from rs3_workbench.db.knowledge import QuestIds, quest_key
from rs3_workbench.errors import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationFailedError,
)

OwnerType = Literal["account", "group"]
_RSN = re.compile(r"^[A-Za-z0-9 _-]{1,12}$")


class Account(BaseModel):
    id: str
    rsn: str
    account_mode: AccountMode
    is_members: bool
    group_id: str | None = None
    # None = never synced, so every requirement that depends on it is "unknown".
    skills: dict[str, SkillLevel] | None = None
    # Keyed by id, or by title if last synced by an older version. Go by the values.
    quests: dict[str, QuestProgress] | None = None
    qp: int | None = None
    qp_max: int | None = None
    synced_at: str | None = None
    unlocks: dict[str, bool] = Field(default_factory=dict)
    preferences: dict[str, Any] = Field(default_factory=dict)
    created_at: str

    def skill_level(self, skill: str) -> int | None:
        name = canonical_skill(skill)
        if self.skills is None or name is None or name not in self.skills:
            return None
        return self.skills[name].level

    def quest(self, title: str) -> QuestProgress | None:
        listed = (self.quests or {}).values()
        if exact := next((quest for quest in listed if quest.title == title), None):
            return exact
        wanted = quest_key(title)
        return next((quest for quest in listed if quest_key(quest.title) == wanted), None)


class UnlockChange(BaseModel):
    account: Account
    # What was recorded for each key that was to change, whether it did or not.
    previous: dict[str, bool | None]
    applied: int
    # Those that somebody had answered otherwise since.
    skipped: int


class AccountContext(BaseModel):
    """Everything request handlers need to know about "who is asking"."""

    model_config = {"arbitrary_types_allowed": True}

    account: Account
    group: Group | None = None
    teammates: list[Account] = Field(default_factory=list)

    @property
    def policy(self) -> AccountPolicy:
        return AccountPolicy.derive(self.account.account_mode, self.account.is_members, self.group)

    def owner(self, owner_type: OwnerType, group_id: str | None = None) -> tuple[OwnerType, str]:
        """Who a new record belongs to. ``group_id`` is the group the player was looking at:
        after a switch, what was meant for the old group must not land in the new one."""
        if owner_type == "account":
            return "account", self.account.id
        if group_id is None:
            raise ValidationFailedError("Name the group this is for")
        if self.group is None or self.group.id != group_id:
            raise ConflictError(
                f"{self.account.rsn} is no longer in the group this was for", group_id=group_id
            )
        return "group", group_id

    def can_access(self, owner_type: str, owner_id: str) -> bool:
        if owner_type == "account":
            return owner_id == self.account.id
        return self.group is not None and owner_id == self.group.id


def _snapshot(
    conn: sqlite3.Connection,
    account_id: str,
    captured_at: str,
    skills: dict[str, SkillLevel],
    previous: tuple[str, int, int] | None,
) -> tuple[str, int, int]:
    totals = (
        sum(s.level for s in skills.values()),
        sum(round(s.xp * 10) for s in skills.values()) // 10,
    )
    if previous is not None and totals == previous[1:]:
        conn.execute(
            "UPDATE skill_snapshots SET last_seen_at = ? WHERE id = ? AND last_seen_at < ?",
            (captured_at, previous[0], captured_at),
        )
        return previous
    snap_id = str(uuid4())
    conn.execute(
        "INSERT INTO skill_snapshots"
        " (id, account_id, captured_at, last_seen_at, total_level, total_xp, skills_json)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            snap_id,
            account_id,
            captured_at,
            captured_at,
            *totals,
            json.dumps({k: v.model_dump() for k, v in skills.items()}),
        ),
    )
    return (snap_id, *totals)


class AccountStore:
    def __init__(
        self,
        workspace: Database,
        clock: Clock = utcnow,
        quest_ids: Callable[[], QuestIds] = QuestIds,
        known_unlocks: frozenset[str] = frozenset(),
    ) -> None:
        self._db = workspace
        self._clock = clock
        self._quest_ids = quest_ids
        self._known_unlocks = known_unlocks

    # -- accounts

    def all(self) -> list[Account]:
        with self._db.read() as conn:
            rows = conn.execute("SELECT * FROM accounts ORDER BY created_at, rsn")
            return [_account(row) for row in rows]

    def context(self, account_id: str) -> AccountContext:
        """What requirements are judged by, so without progress in quests that no longer exist."""
        with self._db.read() as conn:
            ctx = load_context(conn, account_id)
        ids = self._quest_ids()
        return ctx.model_copy(
            update={
                "account": _playable_only(ctx.account, ids),
                "teammates": [_playable_only(mate, ids) for mate in ctx.teammates],
            }
        )

    def create(
        self, *, rsn: str, account_mode: AccountMode, is_members: bool, group_id: str | None = None
    ) -> Account:
        rsn = " ".join(rsn.split())
        if not _RSN.match(rsn):
            raise ValidationFailedError(
                "RuneScape names are 1–12 letters, digits, spaces, hyphens or underscores"
            )
        account_id = str(uuid4())
        with self._db.write() as conn:
            _check_group(conn, account_mode, group_id)
            try:
                conn.execute(
                    "INSERT INTO accounts (id, rsn, account_mode, is_members, group_id, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (account_id, rsn, account_mode, is_members, group_id, iso(self._clock())),
                )
            except sqlite3.IntegrityError as exc:
                raise ConflictError(f"'{rsn}' is already in this workspace") from exc
            return get_account(conn, account_id)

    def update(self, account_id: str, changes: dict[str, Any], *, may_join_groups: bool) -> Account:
        """Apply any of ``account_mode``, ``is_members``, ``group_id``, ``preferences``.

        Naming the group the character is in already isn't joining one. That is judged here,
        under the write lock: by now an administrator may have taken the character out of it.
        """
        with self._db.write() as conn:
            current = get_account(conn, account_id)
            merged = current.model_copy(update=changes)
            is_joining = merged.group_id not in (None, current.group_id)
            if is_joining and not may_join_groups:
                raise ForbiddenError("Only an administrator can let a character into a group")
            _check_group(conn, AccountMode(merged.account_mode), merged.group_id)
            conn.execute(
                "UPDATE accounts SET account_mode = ?, is_members = ?, group_id = ?,"
                " preferences_json = ? WHERE id = ?",
                (
                    merged.account_mode,
                    merged.is_members,
                    merged.group_id,
                    json.dumps(merged.preferences),
                    account_id,
                ),
            )
            if current.group_id and merged.group_id != current.group_id:
                # Someone who has left can no longer see, let alone release, what they claimed.
                # Completed items too: reopening one must not bring the claim back.
                conn.execute(
                    "UPDATE wishlist_items SET claimed_by_account_id = NULL, claimed_at = NULL,"
                    " version = version + 1 WHERE owner_type = 'group' AND owner_id = ?"
                    " AND claimed_by_account_id = ?",
                    (current.group_id, account_id),
                )
            return get_account(conn, account_id)

    def set_unlocks(self, account_id: str, changes: dict[str, bool | None]) -> Account:
        """Record what the player knows; ``None`` returns a key to "unknown"."""
        return self.change_unlocks(account_id, changes).account

    def change_unlocks(
        self,
        account_id: str,
        updates: dict[str, bool | None],
        expected: dict[str, bool | None] | None = None,
    ) -> UnlockChange:
        """The same, and says what was recorded before. With ``expected``, whatever isn't as that
        says by now stays as it is. All in one transaction, so nobody can answer in between."""
        for key in updates:
            try:
                key.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise ValidationFailedError("Unlock keys must be valid UTF-8") from exc
        with self._db.write() as conn:
            unlocks = dict(get_account(conn, account_id).unlocks)
            unknown = [
                key
                for key, value in updates.items()
                if key not in self._known_unlocks and not (value is None and key in unlocks)
            ]
            if unknown:
                raise ValidationFailedError("Unknown unlock key")
            previous = {key: unlocks.get(key) for key in updates}
            applied = {
                key: value
                for key, value in updates.items()
                if expected is None or previous[key] == expected[key]
            }
            for key, value in applied.items():
                if value is None:
                    unlocks.pop(key, None)
                else:
                    unlocks[key] = value
            conn.execute(
                "UPDATE accounts SET unlocks_json = ? WHERE id = ?",
                (json.dumps(unlocks, sort_keys=True), account_id),
            )
            return UnlockChange(
                account=get_account(conn, account_id),
                previous=previous,
                applied=len(applied),
                skipped=len(updates) - len(applied),
            )

    def store_sync(self, account_id: str, data: PlayerData, synced_at: datetime) -> Account:
        with self._db.write() as conn:
            previous = get_account(conn, account_id)
            latest = conn.execute(
                "SELECT id, total_level, total_xp FROM skill_snapshots WHERE account_id = ?"
                " ORDER BY captured_at DESC, rowid DESC LIMIT 1",
                (account_id,),
            ).fetchone()
            previous_snap = (
                (latest["id"], latest["total_level"], latest["total_xp"]) if latest else None
            )
            if previous_snap is None and previous.skills and previous.synced_at:
                previous_snap = _snapshot(
                    conn, account_id, previous.synced_at, previous.skills, None
                )
            if data.skills:
                _snapshot(conn, account_id, iso(synced_at), data.skills, previous_snap)
            conn.execute(
                "UPDATE accounts SET skills_json = ?, quests_json = ?, qp = ?, qp_max = ?,"
                " synced_at = ? WHERE id = ?",
                (
                    json.dumps({k: v.model_dump() for k, v in data.skills.items()}),
                    json.dumps({k: v.model_dump() for k, v in data.quests.items()}),
                    data.qp,
                    data.qp_max,
                    iso(synced_at),
                    account_id,
                ),
            )
            return get_account(conn, account_id)

    def delete(self, account_id: str) -> None:
        with self._db.write() as conn:
            get_account(conn, account_id)
            for table in ("runs", "wishlist_items"):
                conn.execute(
                    f"DELETE FROM {table} WHERE owner_type = 'account' AND owner_id = ?",
                    (account_id,),
                )
            conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))

    # -- groups

    def list_groups(self) -> list[Group]:
        with self._db.read() as conn:
            return [_group(r) for r in conn.execute("SELECT * FROM groups ORDER BY created_at")]

    def create_group(self, *, name: str, mode: GroupMode) -> Group:
        """Transfer rights follow from the mode: ironman groups share items, parties don't."""
        group = Group(str(uuid4()), name.strip(), mode, mode is not GroupMode.CLAN_PARTY)
        if not group.name:
            raise ValidationFailedError("A group needs a name")
        with self._db.write() as conn:
            conn.execute(
                "INSERT INTO groups (id, name, mode, allows_item_transfer, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (group.id, group.name, mode, group.allows_item_transfer, iso(self._clock())),
            )
        return group


def _playable_only(account: Account, ids: QuestIds) -> Account:
    """Jagex goes on listing removed quests, some under the title of their replacement. That one
    comes first, so that it is what ``Account.quest`` finds."""
    if account.quests is None:
        return account
    listed = sorted(account.quests.items(), key=lambda item: item[1].quest_id not in ids.current)
    quests = {key: quest for key, quest in listed if quest.quest_id not in ids.removed}
    return account.model_copy(update={"quests": quests})


def get_account(conn: sqlite3.Connection, account_id: str) -> Account:
    row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
    if row is None:
        raise NotFoundError("Unknown account", account_id=account_id)
    return _account(row)


def load_context(conn: sqlite3.Connection, account_id: str) -> AccountContext:
    """The account and its group as of ``conn``'s transaction.

    Every write calls this for itself. The context a request started with only says who is
    asking: by the time the write lock is held, that player may have left the group.
    """
    account = get_account(conn, account_id)
    if account.group_id is None:
        return AccountContext(account=account)
    group = conn.execute("SELECT * FROM groups WHERE id = ?", (account.group_id,)).fetchone()
    mates = conn.execute(
        "SELECT * FROM accounts WHERE group_id = ? AND id <> ? ORDER BY rsn",
        (account.group_id, account_id),
    )
    return AccountContext(
        account=account, group=_group(group), teammates=[_account(row) for row in mates]
    )


def _check_group(conn: sqlite3.Connection, mode: AccountMode, group_id: str | None) -> None:
    if group_id is None:
        return
    row = conn.execute("SELECT * FROM groups WHERE id = ?", (group_id,)).fetchone()
    if row is None:
        raise NotFoundError("Unknown group", group_id=group_id)
    group = _group(row)
    if not can_join(mode, group.mode):
        raise ValidationFailedError(
            f"A {mode.replace('_', ' ')} account cannot join the "
            f"{group.mode.replace('_', ' ')} group '{group.name}'"
        )


def _account(row: sqlite3.Row) -> Account:
    def load(column: str) -> Any:
        return json.loads(row[column]) if row[column] is not None else None

    return Account(
        id=row["id"],
        rsn=row["rsn"],
        account_mode=row["account_mode"],
        is_members=row["is_members"],
        group_id=row["group_id"],
        skills=load("skills_json"),
        quests=load("quests_json"),
        qp=row["qp"],
        qp_max=row["qp_max"],
        synced_at=row["synced_at"],
        unlocks=load("unlocks_json"),
        preferences=load("preferences_json"),
        created_at=row["created_at"],
    )


def _group(row: sqlite3.Row) -> Group:
    return Group(row["id"], row["name"], GroupMode(row["mode"]), bool(row["allows_item_transfer"]))
