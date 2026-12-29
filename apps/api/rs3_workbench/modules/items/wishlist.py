"""Personal and group wishlists, with claims that exactly one teammate can win."""

import sqlite3
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field, model_validator

from rs3_workbench.clock import Clock, iso, utcnow
from rs3_workbench.core.accounts import AccountContext, OwnerType, load_context
from rs3_workbench.db.connection import Database
from rs3_workbench.errors import (
    ConflictError,
    InvalidStateError,
    NotFoundError,
    StaleVersionError,
    ValidationFailedError,
)


class WishlistItem(BaseModel):
    id: str
    owner_type: OwnerType
    owner_id: str
    created_by_account_id: str | None
    item_name: str
    quantity: int
    note: str
    claimed_by_account_id: str | None
    claimed_by_rsn: str | None
    claimed_at: str | None
    completed: bool
    version: int
    created_at: str


class WishlistDraft(BaseModel):
    item_name: str = Field(min_length=1, max_length=120)
    quantity: int = Field(1, ge=1, le=1_000_000_000)
    note: str = Field("", max_length=500)
    owner_type: OwnerType = "account"
    # Required for a group's list: the group on screen when the item was added.
    group_id: str | None = None

    @model_validator(mode="after")
    def _names_its_group(self) -> "WishlistDraft":
        if (self.owner_type == "group") != (self.group_id is not None):
            raise ValueError("group_id goes with owner_type 'group'")
        return self


class WishlistChanges(BaseModel):
    quantity: int | None = Field(None, ge=1, le=1_000_000_000)
    note: str | None = Field(None, max_length=500)
    completed: bool | None = None


class WishlistStore:
    def __init__(self, workspace: Database, clock: Clock = utcnow) -> None:
        self._db = workspace
        self._clock = clock

    def list_items(self, ctx: AccountContext) -> list[WishlistItem]:
        """This character's own list plus their group's, open items first."""
        with self._db.read() as conn:
            # Same snapshot as the list: whoever has been taken out of the group since the
            # request arrived must not see what was added after.
            ctx = load_context(conn, ctx.account.id)
            rows = conn.execute(
                f"{_SELECT} WHERE (w.owner_type = 'account' AND w.owner_id = ?)"
                " OR (w.owner_type = 'group' AND w.owner_id = ?)"
                " ORDER BY w.completed, w.created_at, w.rowid",
                (ctx.account.id, ctx.group.id if ctx.group else None),
            )
            return [WishlistItem(**dict(row)) for row in rows]

    def wanted_by(self, ctx: AccountContext, item: str) -> set[OwnerType]:
        """Which of these lists an item is still open on."""
        return {
            entry.owner_type
            for entry in self.list_items(ctx)
            if not entry.completed and entry.item_name.casefold() == item.casefold()
        }

    def add(self, ctx: AccountContext, draft: WishlistDraft) -> WishlistItem:
        with self._db.write() as conn:
            return add_item_in(conn, load_context(conn, ctx.account.id), draft, iso(self._clock()))

    def update(
        self, ctx: AccountContext, item_id: str, changes: WishlistChanges, expected_version: int
    ) -> WishlistItem:
        values: dict[str, Any] = changes.model_dump(exclude_none=True)
        with self._db.write() as conn:
            ctx = load_context(conn, ctx.account.id)
            _for_update(conn, ctx, item_id, expected_version)
            assignments = "".join(f", {column} = ?" for column in values)
            conn.execute(
                f"UPDATE wishlist_items SET version = version + 1{assignments} WHERE id = ?",
                (*values.values(), item_id),
            )
            if changes.completed is False:
                _release_departed(conn, item_id)
            return get_item(conn, ctx, item_id)

    def delete(self, ctx: AccountContext, item_id: str, expected_version: int) -> None:
        with self._db.write() as conn:
            delete_item_in(conn, load_context(conn, ctx.account.id), item_id, expected_version)

    def claim(self, ctx: AccountContext, item_id: str) -> WishlistItem:
        """First come, first served. No version needed: the claim itself is the guard."""
        with self._db.write() as conn:
            ctx = load_context(conn, ctx.account.id)
            item = get_item(conn, ctx, item_id)
            if item.owner_type != "group":
                raise ValidationFailedError("Only group wishlist items can be claimed")
            won = conn.execute(
                "UPDATE wishlist_items SET claimed_by_account_id = ?, claimed_at = ?,"
                " version = version + 1"
                " WHERE id = ? AND claimed_by_account_id IS NULL AND completed = 0",
                (ctx.account.id, iso(self._clock()), item_id),
            ).rowcount
            if won:
                return get_item(conn, ctx, item_id)
        if item.completed:
            raise InvalidStateError("That item has already been completed")
        raise ConflictError(
            f"Already claimed by {item.claimed_by_rsn}",
            claimed_by_account_id=item.claimed_by_account_id,
        )

    def release(self, ctx: AccountContext, item_id: str) -> WishlistItem:
        with self._db.write() as conn:
            ctx = load_context(conn, ctx.account.id)
            get_item(conn, ctx, item_id)
            released = conn.execute(
                "UPDATE wishlist_items SET claimed_by_account_id = NULL, claimed_at = NULL,"
                " version = version + 1 WHERE id = ? AND claimed_by_account_id = ?",
                (item_id, ctx.account.id),
            ).rowcount
            if not released:
                raise ConflictError("Only the player who claimed an item can release it")
            return get_item(conn, ctx, item_id)


_SELECT = """
SELECT w.*, a.rsn AS claimed_by_rsn
FROM wishlist_items w LEFT JOIN accounts a ON a.id = w.claimed_by_account_id
"""


def get_item(conn: sqlite3.Connection, ctx: AccountContext, item_id: str) -> WishlistItem:
    row = conn.execute(f"{_SELECT} WHERE w.id = ?", (item_id,)).fetchone()
    if row is None or not ctx.can_access(row["owner_type"], row["owner_id"]):
        raise NotFoundError("Unknown wishlist item", item_id=item_id)
    return WishlistItem(**dict(row))


def add_item_in(
    conn: sqlite3.Connection, ctx: AccountContext, draft: WishlistDraft, now: str
) -> WishlistItem:
    name = draft.item_name.strip()
    if not name:
        raise ValidationFailedError("A wishlist item needs a name")
    item_id = str(uuid4())
    conn.execute(
        "INSERT INTO wishlist_items (id, owner_type, owner_id, created_by_account_id, item_name,"
        " quantity, note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            item_id,
            *ctx.owner(draft.owner_type, draft.group_id),
            ctx.account.id,
            name,
            draft.quantity,
            draft.note.strip(),
            now,
        ),
    )
    return get_item(conn, ctx, item_id)


def delete_item_in(
    conn: sqlite3.Connection, ctx: AccountContext, item_id: str, expected_version: int
) -> None:
    _for_update(conn, ctx, item_id, expected_version)
    conn.execute("DELETE FROM wishlist_items WHERE id = ?", (item_id,))


def _release_departed(conn: sqlite3.Connection, item_id: str) -> None:
    """A reopened item can't be held by someone who is no longer in the group."""
    conn.execute(
        "UPDATE wishlist_items SET claimed_by_account_id = NULL, claimed_at = NULL"
        " WHERE id = ? AND claimed_by_account_id NOT IN"
        " (SELECT id FROM accounts WHERE group_id = wishlist_items.owner_id)",
        (item_id,),
    )


def _for_update(
    conn: sqlite3.Connection, ctx: AccountContext, item_id: str, expected_version: int
) -> WishlistItem:
    item = get_item(conn, ctx, item_id)
    if item.version != expected_version:
        raise StaleVersionError(
            "This wishlist item changed since you loaded it",
            item_id=item_id,
            expected_version=expected_version,
            current_version=item.version,
        )
    return item
