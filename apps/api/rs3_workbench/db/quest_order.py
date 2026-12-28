"""The saved quest order in ``knowledge.db``, and which revision of the guide it came from."""

import sqlite3
from datetime import datetime

from pydantic import BaseModel

from rs3_workbench.adapters.quest_order import OPTIMAL, QuestOrder, QuestOrderEntry
from rs3_workbench.clock import iso
from rs3_workbench.db.knowledge import get_state, set_state

ORDER_STATE = f"quest_order:{OPTIMAL}"


class QuestOrderState(BaseModel):
    page_name: str
    page_id: int
    revid: int
    content_hash: str
    parser_version: int
    # "wiki", or "fixture" for the copy that is bundled.
    origin: str
    fetched_at: str


def save_quest_order(
    conn: sqlite3.Connection, order: QuestOrder, *, origin: str, fetched_at: datetime
) -> int:
    if not order.entries:
        raise ValueError("Refusing to save a quest order without quests")
    conn.execute("DELETE FROM quest_order WHERE track = ?", (order.track,))
    conn.executemany(
        "INSERT INTO quest_order (track, rank, quest_page, length, qp, note)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        [(order.track, e.rank, e.quest_page, e.length, e.qp, e.note) for e in order.entries],
    )
    state = QuestOrderState(
        **order.model_dump(exclude={"track", "entries"}), origin=origin, fetched_at=iso(fetched_at)
    )
    set_state(conn, ORDER_STATE, state.model_dump())
    return len(order.entries)


def load_quest_order(conn: sqlite3.Connection, track: str = OPTIMAL) -> list[QuestOrderEntry]:
    rows = conn.execute(
        "SELECT rank, quest_page, length, qp, note FROM quest_order WHERE track = ? ORDER BY rank",
        (track,),
    )
    return [QuestOrderEntry(**dict(row)) for row in rows]


def quest_order_state(conn: sqlite3.Connection) -> QuestOrderState | None:
    state = get_state(conn, ORDER_STATE)
    return QuestOrderState.model_validate(state) if state else None
