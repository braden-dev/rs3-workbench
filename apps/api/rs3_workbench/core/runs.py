"""Runs: resumable checklists with pins and a stack of detours.

Every run belongs to one character. The schema leaves room for a group to own one, but sharing
needs a cursor and a detour stack per participant, so until that exists nothing creates, shows
or changes a group's run.

Every mutation takes the version the caller last saw and fails with a 409 if the run has
moved on. The ``*_in`` functions work inside a caller's transaction, so that applying an AI
proposal and recording that it was applied commit together.
"""

import json
import sqlite3
from collections import Counter, defaultdict
from hashlib import sha256
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from rs3_workbench.clock import Clock, iso, utcnow
from rs3_workbench.core.accounts import AccountContext, load_context
from rs3_workbench.core.steps import StepDraft
from rs3_workbench.db.connection import Database
from rs3_workbench.errors import (
    InvalidStateError,
    NotFoundError,
    StalePreviewError,
    StaleVersionError,
    ValidationFailedError,
)

RunStatus = Literal["active", "paused", "completed", "archived"]
OPEN_STATUSES = ("active", "paused")


class RunStep(BaseModel):
    id: str
    step_fingerprint: str
    section: str
    title: str
    detail: dict[str, Any]
    checked: bool
    checked_at: str | None


class RunPin(BaseModel):
    id: str
    trigger_step_id: str | None
    text: str
    resolved: bool
    # True once the run is standing on the step this pin was waiting for.
    due: bool = False


class Breadcrumb(BaseModel):
    id: str
    title: str
    active_step_title: str | None


class RunSummary(BaseModel):
    id: str
    module_id: str
    title: str
    target_entity: str | None
    parent_run_id: str | None
    open_detour_id: str | None
    status: RunStatus
    version: int
    steps_total: int
    steps_checked: int
    created_at: str
    updated_at: str


class Run(RunSummary):
    created_by_account_id: str | None
    module_state_version: int
    source_page_id: int | None
    source_revid: int | None
    parser_version: int | None
    active_step_id: str | None
    state: dict[str, Any]
    steps: list[RunStep]
    pins: list[RunPin]
    # Outermost ancestor first; excludes this run.
    breadcrumbs: list[Breadcrumb]


class RunDraft(BaseModel):
    module_id: str
    title: str = Field(min_length=1, max_length=200)
    target_entity: str | None = None
    module_state_version: int = 1
    source_page_id: int | None = None
    source_revid: int | None = None
    parser_version: int | None = None
    state: dict[str, Any] = Field(default_factory=dict)
    steps: list[StepDraft] = Field(default_factory=list)


class StepChange(BaseModel):
    title: str
    section: str
    was_checked: bool = False


class PreviewApproval(BaseModel):
    """Consent to exactly one previewed result. The hash covers the run, its version, the
    guide's contents and what would be kept and lost; if any differ, it doesn't match."""

    parser_version: int | None
    preview_hash: str


class ReconcileReport(BaseModel):
    """How a refreshed guide lines up with a run in progress."""

    applied: bool
    needs_confirmation: bool
    matched: int
    added: list[StepChange]
    removed: list[StepChange]
    # Wording that appears more than once, so there is no telling which step a tick belongs to.
    ambiguous: list[StepChange]
    # Send back to apply this result.
    approval: PreviewApproval
    run: Run


class RunEngine:
    def __init__(self, workspace: Database, clock: Clock = utcnow) -> None:
        self._db = workspace
        self._clock = clock

    @property
    def now(self) -> str:
        return iso(self._clock())

    # -- queries

    def list_runs(self, ctx: AccountContext, *, include_closed: bool = False) -> list[RunSummary]:
        status = "" if include_closed else " AND r.status IN ('active', 'paused')"
        with self._db.read() as conn:
            rows = conn.execute(
                f"{_SUMMARY_SQL} WHERE {_IS_OWN_RUN}{status}"
                " ORDER BY r.status = 'active' DESC, r.updated_at DESC",
                (ctx.account.id,),
            )
            return [RunSummary(**dict(row)) for row in rows]

    def get(self, ctx: AccountContext, run_id: str) -> Run:
        with self._db.read() as conn:
            return get_run(conn, ctx, run_id)

    def find_open(self, ctx: AccountContext, module_id: str, target_entity: str) -> str | None:
        with self._db.read() as conn:
            return find_open_in(conn, ctx, module_id, target_entity)

    # -- lifecycle

    def start(self, ctx: AccountContext, draft: RunDraft) -> Run:
        """Begin a top-level run. The character's current run is paused, never discarded."""
        with self._db.write() as conn:
            ctx = load_context(conn, ctx.account.id)
            run, _ = start_in(conn, ctx, draft, self.now)
            return run

    def push_detour(
        self, ctx: AccountContext, parent_id: str, draft: RunDraft, expected_version: int
    ) -> Run:
        with self._db.write() as conn:
            return push_detour_in(conn, ctx, parent_id, draft, expected_version, self.now)

    def finish(
        self,
        ctx: AccountContext,
        run_id: str,
        expected_version: int,
        *,
        outcome: Literal["completed", "archived"] = "completed",
    ) -> Run:
        """Close a run. Closing a detour pops back to its parent, which is returned."""
        with self._db.write() as conn:
            return finish_in(conn, ctx, run_id, expected_version, outcome, self.now)

    def pause(self, ctx: AccountContext, run_id: str, expected_version: int) -> Run:
        with self._db.write() as conn:
            run = _for_update(conn, ctx, run_id, expected_version)
            if run.status != "active":
                raise InvalidStateError("Only the active run can be paused")
            _touch(conn, run_id, self.now, status="paused")
            return get_run(conn, ctx, run_id)

    def resume(self, ctx: AccountContext, run_id: str, expected_version: int) -> Run:
        with self._db.write() as conn:
            run = _for_update(conn, ctx, run_id, expected_version)
            if run.status != "paused":
                raise InvalidStateError(f"A run that is {run.status} cannot be resumed")
            if run.open_detour_id:
                raise InvalidStateError(
                    "This run is waiting on a detour; resume or pop that first",
                    open_detour_id=run.open_detour_id,
                )
            _pause_active_run(conn, ctx, self.now)
            _touch(conn, run_id, self.now, status="active")
            return get_run(conn, ctx, run_id)

    # -- steps

    def set_step_checked(
        self,
        ctx: AccountContext,
        run_id: str,
        step_id: str,
        checked: bool,
        expected_version: int,
    ) -> Run:
        with self._db.write() as conn:
            return set_step_checked_in(
                conn, ctx, run_id, step_id, checked, expected_version, self.now
            )

    def set_active_step(
        self, ctx: AccountContext, run_id: str, step_id: str, expected_version: int
    ) -> Run:
        with self._db.write() as conn:
            run = _progress_for_update(conn, ctx, run_id, expected_version)
            _find_step(run, step_id)
            _touch(conn, run_id, self.now, active_step_id=step_id)
            return get_run(conn, ctx, run_id)

    # -- pins

    def add_pin(
        self,
        ctx: AccountContext,
        run_id: str,
        text: str,
        trigger_step_id: str | None,
        expected_version: int,
    ) -> Run:
        with self._db.write() as conn:
            run, _ = add_pin_in(
                conn, ctx, run_id, text, trigger_step_id, expected_version, self.now
            )
            return run

    def resolve_pin(
        self, ctx: AccountContext, run_id: str, pin_id: str, resolved: bool, expected_version: int
    ) -> Run:
        with self._db.write() as conn:
            _for_update(conn, ctx, run_id, expected_version)
            changed = conn.execute(
                "UPDATE run_pins SET resolved = ? WHERE id = ? AND run_id = ?",
                (resolved, pin_id, run_id),
            ).rowcount
            if not changed:
                raise NotFoundError("Unknown pin", pin_id=pin_id)
            _touch(conn, run_id, self.now)
            return get_run(conn, ctx, run_id)

    def delete_pin(
        self, ctx: AccountContext, run_id: str, pin_id: str, expected_version: int
    ) -> Run:
        with self._db.write() as conn:
            return delete_pin_in(conn, ctx, run_id, pin_id, expected_version, self.now)

    # -- reconciliation

    def require_editable(self, ctx: AccountContext, run_id: str, expected_version: int) -> Run:
        """The run, if ``reconcile`` could change it now. Asked before the slow part, a
        download; ``reconcile`` itself checks again."""
        with self._db.read() as conn:
            return _progress_for_update(conn, ctx, run_id, expected_version)

    def reconcile(
        self,
        ctx: AccountContext,
        run_id: str,
        draft: RunDraft,
        expected_version: int,
        approval: PreviewApproval | None = None,
    ) -> ReconcileReport:
        """Re-snapshot a run from a refreshed guide, carrying progress across by fingerprint.

        If any tick would be lost or could belong to more than one step, nothing is written
        until the caller repeats the request with the ``approval`` from this report.
        """
        with self._db.write() as conn:
            run = _progress_for_update(conn, ctx, run_id, expected_version)
            plan = _plan_reconciliation(run.steps, draft.steps)
            preview = PreviewApproval(
                parser_version=draft.parser_version, preview_hash=_preview_hash(run, draft, plan)
            )
            if approval is not None and approval != preview:
                raise StalePreviewError(
                    "The guide changed again since you looked at this; check the new comparison",
                    run_id=run_id,
                )
            blocked = plan.loses_progress and approval is None
            if not blocked:
                _apply_reconciliation(conn, run, draft, plan, self.now)
                run = get_run(conn, ctx, run_id)
            return ReconcileReport(
                applied=not blocked,
                needs_confirmation=blocked,
                matched=len(plan.kept),
                added=[StepChange(title=s.title, section=s.section) for s in plan.added],
                removed=[_change(s) for s in plan.removed],
                ambiguous=[_change(s) for s in plan.ambiguous],
                approval=preview,
                run=run,
            )


# -------------------------------------------------------------- transaction-scoped operations

_SUMMARY_SQL = """
SELECT r.id, r.module_id, r.title, r.target_entity, r.parent_run_id,
       r.status, r.version, r.created_at, r.updated_at,
       (SELECT c.id FROM runs c WHERE c.parent_run_id = r.id
         AND c.status IN ('active', 'paused')) AS open_detour_id,
       (SELECT count(*) FROM run_steps s WHERE s.run_id = r.id) AS steps_total,
       (SELECT count(*) FROM run_steps s WHERE s.run_id = r.id AND s.checked) AS steps_checked
FROM runs r
"""
_IS_OWN_RUN = "r.owner_type = 'account' AND r.owner_id = ?"


def get_run(conn: sqlite3.Connection, ctx: AccountContext, run_id: str) -> Run:
    summary = conn.execute(
        f"{_SUMMARY_SQL} WHERE r.id = ? AND {_IS_OWN_RUN}", (run_id, ctx.account.id)
    ).fetchone()
    # Another owner's run is reported as missing, so ids don't reveal private runs.
    if summary is None:
        raise NotFoundError("Unknown run", run_id=run_id)
    row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    steps = [
        RunStep(
            id=step["id"],
            step_fingerprint=step["step_fingerprint"],
            section=step["section"],
            title=step["title"],
            detail=json.loads(step["detail_json"]),
            checked=step["checked"],
            checked_at=step["checked_at"],
        )
        for step in conn.execute(
            "SELECT * FROM run_steps WHERE run_id = ? ORDER BY sort_order", (run_id,)
        )
    ]
    pins = [
        RunPin(
            id=pin["id"],
            trigger_step_id=pin["trigger_step_id"],
            text=pin["text"],
            resolved=pin["resolved"],
            due=not pin["resolved"]
            and pin["trigger_step_id"] is not None
            and pin["trigger_step_id"] == row["active_step_id"],
        )
        for pin in conn.execute(
            "SELECT * FROM run_pins WHERE run_id = ? ORDER BY created_at, rowid", (run_id,)
        )
    ]
    return Run(
        **dict(summary),
        created_by_account_id=row["created_by_account_id"],
        module_state_version=row["module_state_version"],
        source_page_id=row["source_page_id"],
        source_revid=row["source_revid"],
        parser_version=row["parser_version"],
        active_step_id=row["active_step_id"],
        state=json.loads(row["state_json"]),
        steps=steps,
        pins=pins,
        breadcrumbs=_breadcrumbs(conn, row["parent_run_id"]),
    )


def find_open_in(
    conn: sqlite3.Connection, ctx: AccountContext, module_id: str, target_entity: str
) -> str | None:
    """The id of a run of this that is active or paused, the active one first."""
    row = conn.execute(
        f"SELECT r.id FROM runs r WHERE {_IS_OWN_RUN} AND r.module_id = ? AND r.target_entity = ?"
        " AND r.status IN ('active', 'paused') ORDER BY r.status = 'active' DESC, r.rowid DESC",
        (ctx.account.id, module_id, target_entity),
    ).fetchone()
    return row["id"] if row else None


def start_in(
    conn: sqlite3.Connection, ctx: AccountContext, draft: RunDraft, now: str
) -> tuple[Run, str | None]:
    """The new run, and the id of the one that was paused for it."""
    paused_id = _pause_active_run(conn, ctx, now)
    run_id = _insert_run(conn, ctx, draft, parent_id=None, now=now)
    return get_run(conn, ctx, run_id), paused_id


def unstart_in(
    conn: sqlite3.Connection,
    ctx: AccountContext,
    run_id: str,
    paused_id: str | None,
    expected_version: int,
    now: str,
) -> tuple[Run, str | None]:
    """Puts away a run that nothing has been done in yet, and goes on with the one that was
    paused for it, if that still can. Returns both; the second is an id."""
    run = finish_in(conn, ctx, run_id, expected_version, "archived", now)
    if paused_id is None:
        return run, None
    try:
        paused = get_run(conn, ctx, paused_id)
    except NotFoundError:
        return run, None
    if paused.status != "paused" or paused.open_detour_id:
        return run, None  # it was closed meanwhile, or has a detour to come back from
    _touch(conn, paused_id, now, status="active")
    return run, paused_id


def push_detour_in(
    conn: sqlite3.Connection,
    ctx: AccountContext,
    parent_id: str,
    draft: RunDraft,
    expected_version: int,
    now: str,
) -> Run:
    parent = _for_update(conn, ctx, parent_id, expected_version)
    if parent.status != "active":
        raise InvalidStateError("Detours can only be pushed from the active run")
    # active_step_id is left alone: it is where popping returns to.
    _touch(conn, parent_id, now, status="paused")
    run_id = _insert_run(conn, ctx, draft, parent_id=parent_id, now=now)
    return get_run(conn, ctx, run_id)


def finish_in(
    conn: sqlite3.Connection,
    ctx: AccountContext,
    run_id: str,
    expected_version: int,
    outcome: Literal["completed", "archived"],
    now: str,
) -> Run:
    run = _open_for_update(conn, ctx, run_id, expected_version)
    if run.open_detour_id:
        raise InvalidStateError(
            "Finish or abandon the open detour first", open_detour_id=run.open_detour_id
        )
    _touch(conn, run_id, now, status=outcome)
    if run.parent_run_id is None:
        return get_run(conn, ctx, run_id)
    # A detour closed from the paused list must not displace whatever is being played now.
    if run.status == "active":
        _touch(conn, run.parent_run_id, now, status="active")
    return get_run(conn, ctx, run.parent_run_id)


def set_step_checked_in(
    conn: sqlite3.Connection,
    ctx: AccountContext,
    run_id: str,
    step_id: str,
    checked: bool,
    expected_version: int,
    now: str,
) -> Run:
    run = _progress_for_update(conn, ctx, run_id, expected_version)
    index = _find_step(run, step_id)
    run.steps[index].checked = checked
    conn.execute(
        "UPDATE run_steps SET checked = ?, checked_at = ? WHERE id = ?",
        (checked, now if checked else None, step_id),
    )
    if checked:
        ahead = [*run.steps[index + 1 :], *run.steps[: index + 1]]
        active = next((step.id for step in ahead if not step.checked), step_id)
    else:
        active = step_id
    _touch(conn, run_id, now, active_step_id=active)
    return get_run(conn, ctx, run_id)


class StepState(BaseModel):
    """One step and the cursor as they were, for undoing a change to them."""

    step_id: str
    checked: bool
    checked_at: str | None
    active_step_id: str | None

    @classmethod
    def of(cls, run: Run, step_id: str) -> "StepState":
        step = run.steps[_find_step(run, step_id)]
        return cls(
            step_id=step_id,
            checked=step.checked,
            checked_at=step.checked_at,
            active_step_id=run.active_step_id,
        )


def restore_step_in(
    conn: sqlite3.Connection,
    ctx: AccountContext,
    run_id: str,
    before: StepState,
    expected_version: int,
    now: str,
) -> Run:
    run = _progress_for_update(conn, ctx, run_id, expected_version)
    _find_step(run, before.step_id)
    conn.execute(
        "UPDATE run_steps SET checked = ?, checked_at = ? WHERE id = ?",
        (before.checked, before.checked_at, before.step_id),
    )
    _touch(conn, run_id, now, active_step_id=before.active_step_id)
    return get_run(conn, ctx, run_id)


def add_pin_in(
    conn: sqlite3.Connection,
    ctx: AccountContext,
    run_id: str,
    text: str,
    trigger_step_id: str | None,
    expected_version: int,
    now: str,
) -> tuple[Run, str]:
    run = _open_for_update(conn, ctx, run_id, expected_version)
    if not text.strip():
        raise ValidationFailedError("A pin needs some text")
    if trigger_step_id is not None:
        _find_step(run, trigger_step_id)
    pin_id = str(uuid4())
    conn.execute(
        "INSERT INTO run_pins (id, run_id, trigger_step_id, text, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (pin_id, run_id, trigger_step_id, text.strip(), now),
    )
    _touch(conn, run_id, now)
    return get_run(conn, ctx, run_id), pin_id


def delete_pin_in(
    conn: sqlite3.Connection,
    ctx: AccountContext,
    run_id: str,
    pin_id: str,
    expected_version: int,
    now: str,
) -> Run:
    _for_update(conn, ctx, run_id, expected_version)
    deleted = conn.execute(
        "DELETE FROM run_pins WHERE id = ? AND run_id = ?", (pin_id, run_id)
    ).rowcount
    if not deleted:
        raise NotFoundError("Unknown pin", pin_id=pin_id)
    _touch(conn, run_id, now)
    return get_run(conn, ctx, run_id)


# ---------------------------------------------------------------------------- internals


def _for_update(
    conn: sqlite3.Connection, ctx: AccountContext, run_id: str, expected_version: int
) -> Run:
    """Load inside a write transaction, so the version check and the write can't be split."""
    run = get_run(conn, ctx, run_id)
    if run.version != expected_version:
        raise StaleVersionError(
            "This run changed since you loaded it",
            run_id=run_id,
            expected_version=expected_version,
            current_version=run.version,
        )
    return run


def _open_for_update(
    conn: sqlite3.Connection, ctx: AccountContext, run_id: str, expected_version: int
) -> Run:
    run = _for_update(conn, ctx, run_id, expected_version)
    if run.status not in OPEN_STATUSES:
        raise InvalidStateError(f"This run is already {run.status}")
    return run


def _progress_for_update(
    conn: sqlite3.Connection, ctx: AccountContext, run_id: str, expected_version: int
) -> Run:
    """For changes to steps or the cursor. While a detour is open the cursor is where it will
    return to, so nothing may move it."""
    run = _open_for_update(conn, ctx, run_id, expected_version)
    if run.open_detour_id:
        raise InvalidStateError(
            "This run is waiting on a detour; finish or abandon that first",
            open_detour_id=run.open_detour_id,
        )
    return run


def _touch(conn: sqlite3.Connection, run_id: str, now: str, **columns: Any) -> None:
    assignments = "".join(f", {column} = ?" for column in columns)
    conn.execute(
        f"UPDATE runs SET version = version + 1, updated_at = ?{assignments} WHERE id = ?",
        (now, *columns.values(), run_id),
    )


def _pause_active_run(conn: sqlite3.Connection, ctx: AccountContext, now: str) -> str | None:
    row = conn.execute(
        "SELECT id FROM runs WHERE owner_type = 'account' AND owner_id = ? AND status = 'active'",
        (ctx.account.id,),
    ).fetchone()
    if row is None:
        return None
    _touch(conn, row["id"], now, status="paused")
    return row["id"]


def _insert_run(
    conn: sqlite3.Connection,
    ctx: AccountContext,
    draft: RunDraft,
    *,
    parent_id: str | None,
    now: str,
) -> str:
    run_id = str(uuid4())
    step_ids = [str(uuid4()) for _ in draft.steps]
    conn.execute(
        "INSERT INTO runs (id, owner_type, owner_id, created_by_account_id, module_id,"
        " module_state_version, title, target_entity, parent_run_id, status, source_page_id,"
        " source_revid, parser_version, active_step_id, state_json, created_at, updated_at)"
        " VALUES (?, 'account', ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?)",
        (
            run_id,
            ctx.account.id,
            ctx.account.id,
            draft.module_id,
            draft.module_state_version,
            draft.title.strip(),
            draft.target_entity,
            parent_id,
            draft.source_page_id,
            draft.source_revid,
            draft.parser_version,
            step_ids[0] if step_ids else None,
            json.dumps(draft.state, ensure_ascii=False),
            now,
            now,
        ),
    )
    for order, (step_id, step) in enumerate(zip(step_ids, draft.steps, strict=True)):
        _insert_step(conn, run_id, step_id, order, step)
    return run_id


def _insert_step(
    conn: sqlite3.Connection, run_id: str, step_id: str, order: int, step: StepDraft
) -> None:
    conn.execute(
        "INSERT INTO run_steps (id, run_id, step_fingerprint, sort_order, section, title,"
        " detail_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            step_id,
            run_id,
            step.fingerprint,
            order,
            step.section,
            step.title,
            json.dumps(step.detail, ensure_ascii=False),
        ),
    )


def _find_step(run: Run, step_id: str) -> int:
    for index, step in enumerate(run.steps):
        if step.id == step_id:
            return index
    raise NotFoundError("That step is not part of this run", step_id=step_id)


def _breadcrumbs(conn: sqlite3.Connection, parent_id: str | None) -> list[Breadcrumb]:
    rows = conn.execute(
        """
        WITH RECURSIVE ancestors (id, title, parent_run_id, active_step_id, depth) AS (
            SELECT id, title, parent_run_id, active_step_id, 0 FROM runs WHERE id = ?
            UNION ALL
            SELECT r.id, r.title, r.parent_run_id, r.active_step_id, a.depth + 1
            FROM runs r JOIN ancestors a ON r.id = a.parent_run_id
        )
        SELECT a.id, a.title, s.title AS active_step_title
        FROM ancestors a LEFT JOIN run_steps s ON s.id = a.active_step_id
        ORDER BY a.depth DESC
        """,
        (parent_id,),
    )
    return [Breadcrumb(**dict(row)) for row in rows]


class _Reconciliation(BaseModel):
    # Position in the new guide -> the existing step that continues there.
    kept: dict[int, RunStep]
    added: list[StepDraft]
    removed: list[RunStep]
    ambiguous: list[RunStep]

    @property
    def loses_progress(self) -> bool:
        return any(step.checked for step in [*self.removed, *self.ambiguous])


def _plan_reconciliation(old: list[RunStep], new: list[StepDraft]) -> _Reconciliation:
    new_counts = Counter(step.fingerprint for step in new)
    old_by_print: dict[str, list[RunStep]] = defaultdict(list)
    for step in old:
        old_by_print[step.step_fingerprint].append(step)

    # With every step where it was, repeated wording is no puzzle: nothing has moved.
    is_same_list = [s.step_fingerprint for s in old] == [s.fingerprint for s in new]

    def is_certain(fingerprint: str) -> bool:
        # Repeats are never paired up by order, not even an equal number of them: a guide that
        # drops the first "Climb down" and adds another at the end has as many as before.
        return is_same_list or len(old_by_print[fingerprint]) == new_counts[fingerprint] == 1

    queues = {f: iter(steps) for f, steps in old_by_print.items() if is_certain(f)}
    kept = {
        position: next(queues[step.fingerprint])
        for position, step in enumerate(new)
        if step.fingerprint in queues
    }
    return _Reconciliation(
        kept=kept,
        added=[step for position, step in enumerate(new) if position not in kept],
        removed=[s for s in old if new_counts[s.step_fingerprint] == 0],
        ambiguous=[
            s for s in old if new_counts[s.step_fingerprint] and not is_certain(s.step_fingerprint)
        ],
    )


def _preview_hash(run: Run, draft: RunDraft, plan: _Reconciliation) -> str:
    content = {
        "run": [run.id, run.version],
        "draft": draft.model_dump(mode="json"),
        "kept": {position: step.id for position, step in plan.kept.items()},
        "lost": [step.id for step in [*plan.removed, *plan.ambiguous]],
    }
    return sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def _apply_reconciliation(
    conn: sqlite3.Connection, run: Run, draft: RunDraft, plan: _Reconciliation, now: str
) -> None:
    order_ids: list[str] = []
    checked: set[str] = set()
    for position, step in enumerate(draft.steps):
        if existing := plan.kept.get(position):
            conn.execute(
                "UPDATE run_steps SET sort_order = ?, section = ?, title = ?, detail_json = ?"
                " WHERE id = ?",
                (
                    position,
                    step.section,
                    step.title,
                    json.dumps(step.detail, ensure_ascii=False),
                    existing.id,
                ),
            )
            order_ids.append(existing.id)
            if existing.checked:
                checked.add(existing.id)
        else:
            step_id = str(uuid4())
            _insert_step(conn, run.id, step_id, position, step)
            order_ids.append(step_id)
    # Pins on dropped steps survive, just without a trigger (ON DELETE SET NULL).
    for stale in [*plan.removed, *plan.ambiguous]:
        conn.execute("DELETE FROM run_steps WHERE id = ?", (stale.id,))

    active = run.active_step_id
    if active not in order_ids:
        active = next((s for s in order_ids if s not in checked), None) or (
            order_ids[-1] if order_ids else None
        )
    _touch(
        conn,
        run.id,
        now,
        active_step_id=active,
        source_page_id=draft.source_page_id,
        source_revid=draft.source_revid,
        parser_version=draft.parser_version,
        state_json=json.dumps(draft.state, ensure_ascii=False),
    )


def _change(step: RunStep) -> StepChange:
    return StepChange(title=step.title, section=step.section, was_checked=step.checked)
