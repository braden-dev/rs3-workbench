"""One write path for editing, proposal execution and Undo. Caller owns the transaction."""

import sqlite3
from uuid import uuid4

from rs3_workbench.core.accounts import AccountContext, get_account
from rs3_workbench.errors import NotFoundError, StaleVersionError, ValidationFailedError
from rs3_workbench.modules.items.wishlist import WishlistDraft, add_item_in
from rs3_workbench.modules.notes.models import (
    AddStep,
    ChangeStep,
    NoteDraft,
    NotePatch,
    Reorder,
    StepDraft,
    Target,
    inline,
)


class StoredStep(StepDraft):
    id: str
    created_at: str
    updated_at: str


class Snapshot(NoteDraft):
    steps: list[StoredStep]
    archived: bool
    version: int


def step(draft: StepDraft, now: str) -> StoredStep:
    return StoredStep(
        **draft.model_dump(include=set(StepDraft.model_fields)),
        id=str(uuid4()),
        created_at=now,
        updated_at=now,
    )


def require(
    conn: sqlite3.Connection, account: str, nid: str, version: int | None = None
) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM notes WHERE id=? AND account_id=?", (nid, account)).fetchone()
    if not row:
        raise NotFoundError("Unknown note")
    if version is not None and row["version"] != version:
        raise StaleVersionError(
            "This note changed. Reload it before editing.", current_version=row["version"]
        )
    return row


def snapshot(
    conn: sqlite3.Connection, account: str, nid: str, version: int | None = None
) -> Snapshot:
    row = require(conn, account, nid, version)
    steps = []
    for entry in conn.execute("SELECT * FROM note_steps WHERE note_id=? ORDER BY position", (nid,)):
        values = {k: entry[k] for k in StoredStep.model_fields}
        values["checked"] = bool(values["checked"])
        steps.append(StoredStep(**values))
    return Snapshot(
        title=row["title"],
        body_md=row["body_md"],
        steps=steps,
        pinned=bool(row["pinned"]),
        archived=bool(row["archived"]),
        version=row["version"],
    )


def create(conn: sqlite3.Connection, account: str, draft: NoteDraft, now: str) -> str:
    get_account(conn, account)
    if (
        conn.execute("SELECT count(*) FROM notes WHERE account_id=?", (account,)).fetchone()[0]
        >= 500
    ):
        raise ValidationFailedError("A character can have at most 500 notes")
    nid = str(uuid4())
    conn.execute(
        "INSERT INTO notes(id,account_id,title,body_md,pinned,created_at,updated_at)"
        " VALUES(?,?,?,?,?,?,?)",
        (nid, account, draft.title, draft.body_md, draft.pinned, now, now),
    )
    _replace_steps(conn, account, nid, [step(s, now) for s in draft.steps])
    _index(conn, account, nid, draft)
    return nid


def save(
    conn: sqlite3.Connection,
    account: str,
    nid: str,
    draft: Snapshot,
    now: str,
    *,
    replace_steps: bool = True,
) -> None:
    require(conn, account, nid, draft.version)
    # Appending drafts can exceed the combined size limit.
    NoteDraft(title=draft.title, body_md=draft.body_md, steps=draft.steps)
    conn.execute(
        "UPDATE notes SET title=?,body_md=?,pinned=?,archived=?,version=version+1,"
        "updated_at=? WHERE id=?",
        (draft.title, draft.body_md, draft.pinned, draft.archived, now, nid),
    )
    if replace_steps:
        _replace_steps(conn, account, nid, draft.steps)
    _index(conn, account, nid, draft)


def _replace_steps(
    conn: sqlite3.Connection, account: str, nid: str, steps: list[StoredStep]
) -> None:
    old = {
        r[0]
        for r in conn.execute(
            "SELECT target_key FROM note_steps WHERE note_id=? AND kind='note'", (nid,)
        )
    }
    conn.execute("DELETE FROM note_steps WHERE note_id=?", (nid,))
    for i, s in enumerate(steps):
        if s.kind == "note" and s.target_key not in old:
            require(conn, account, s.target_key)
        if (
            s.wishlist_item_id
            and not conn.execute(
                "SELECT 1 FROM wishlist_items WHERE owner_type='account' AND owner_id=? "
                "AND id=? AND item_name=? COLLATE NOCASE",
                (account, s.wishlist_item_id, s.target_key),
            ).fetchone()
        ):
            raise NotFoundError("Unknown wishlist item")
        conn.execute(
            "INSERT INTO note_steps(id,note_id,position,kind,label,target_key,target_level,"
            "target_xp,wishlist_item_id,checked,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                s.id,
                nid,
                i,
                s.kind,
                s.label,
                s.target_key,
                s.target_level,
                s.target_xp,
                s.wishlist_item_id,
                s.checked,
                s.created_at,
                s.updated_at,
            ),
        )
    # UNION de-duplicates even corrupt cycles. Inline mentions never imply a dependency.
    if (
        any(s.kind == "note" for s in steps)
        and conn.execute(
            """
        WITH RECURSIVE children(id) AS (
            SELECT target_key FROM note_steps WHERE note_id=? AND kind='note'
            UNION
            SELECT s.target_key FROM children c JOIN notes n ON n.id=c.id
            JOIN note_steps s ON s.note_id=n.id WHERE n.account_id=? AND s.kind='note'
        ) SELECT 1 FROM children WHERE id=? LIMIT 1""",
            (nid, account, nid),
        ).fetchone()
    ):
        raise ValidationFailedError("A plan cannot depend on itself, even through another plan")


def _index(conn: sqlite3.Connection, account: str, nid: str, draft: NoteDraft) -> None:
    conn.execute("DELETE FROM note_links WHERE source_note_id=?", (nid,))
    links = [target for _, target in inline(draft.body_md)]
    links.extend(
        Target(kind=s.kind, target_key=s.target_key, label=s.label)
        for s in draft.steps
        if s.kind != "text"
    )
    owned = {r[0] for r in conn.execute("SELECT id FROM notes WHERE account_id=?", (account,))}
    conn.executemany(
        "INSERT OR IGNORE INTO note_links VALUES(?,?,?,?)",
        (
            (nid, t.kind, t.target_key, t.label)
            for t in links
            if t.kind != "note" or t.target_key in owned
        ),
    )


def delete(conn: sqlite3.Connection, account: str, nid: str, version: int) -> None:
    require(conn, account, nid, version)
    conn.execute("DELETE FROM note_links WHERE target_kind='note' AND target_key=?", (nid,))
    # Retain the execution receipt for idempotency, but forget any previous
    # text or steps stored for Undo. Creation receipts contain only the id.
    conn.execute(
        """UPDATE proposal_executions
           SET result_json=json_set(result_json,'$.undo',NULL,'$.post_apply_version',NULL)
           WHERE actor_account_id=? AND proposal_type IN ('add_to_note','rewrite_note')
             AND json_extract(result_json,'$.note_id')=?""",
        (account, nid),
    )
    conn.execute("DELETE FROM notes WHERE id=?", (nid,))


def edit(
    conn: sqlite3.Connection,
    ctx: AccountContext,
    nid: str,
    change: NotePatch | AddStep | ChangeStep | Reorder,
    now: str,
    sid: str | None = None,
) -> None:
    draft = snapshot(conn, ctx.account.id, nid, change.expected_version)
    if isinstance(change, NotePatch):
        fields = change.model_dump(exclude={"expected_version"}, exclude_unset=True)
        if not fields or None in fields.values():
            raise ValidationFailedError("Provide a title, body, pin or archive change")
        draft = Snapshot.model_validate(draft.model_dump() | fields)
    elif isinstance(change, AddStep):
        draft.steps.append(step(change, now))
    elif isinstance(change, Reorder):
        by_id = {s.id: s for s in draft.steps}
        if len(change.step_ids) != len(by_id) or set(change.step_ids) != by_id.keys():
            raise ValidationFailedError("Include each step exactly once")
        draft.steps = [by_id[i] for i in change.step_ids]
    else:
        old = next((s for s in draft.steps if s.id == sid), None)
        if old is None:
            raise NotFoundError("Unknown step")
        fields = change.model_dump(
            exclude={"expected_version", "add_to_wishlist"}, exclude_unset=True
        )
        updated = StoredStep.model_validate(old.model_dump() | fields | {"updated_at": now})
        if change.add_to_wishlist:
            if updated.kind != "item" or updated.wishlist_item_id:
                raise ValidationFailedError("Choose an unlinked item")
            updated.wishlist_item_id = add_item_in(
                conn, ctx, WishlistDraft(item_name=updated.target_key), now
            ).id
        draft.steps[draft.steps.index(old)] = updated
    save(conn, ctx.account.id, nid, draft, now, replace_steps=not isinstance(change, NotePatch))
