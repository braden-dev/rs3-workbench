"""Loading knowledge from local files: the bundled golden fixtures or a Bucket snapshot."""

import json
from importlib import resources
from pathlib import Path
from typing import Any

from rs3_workbench.adapters.quest_order import QuestOrder
from rs3_workbench.adapters.wiki_bucket import BUCKETS, load_snapshot
from rs3_workbench.adapters.wiki_pages import PageSource, QuickGuide, parse_quick_guide
from rs3_workbench.clock import Clock, iso, utcnow
from rs3_workbench.db.connection import Database
from rs3_workbench.db.guides import load_guide, save_guide
from rs3_workbench.db.knowledge import (
    BUCKET_TABLES,
    add_alias,
    get_state,
    replace_bucket_scope,
    set_state,
)
from rs3_workbench.db.quest_order import quest_order_state, save_quest_order

GOLDEN_DIR = Path(str(resources.files("rs3_workbench") / "fixtures" / "golden"))


def golden_guides(directory: Path = GOLDEN_DIR) -> list[QuickGuide]:
    entries = json.loads((directory / "guides.json").read_text("utf-8"))
    return [
        parse_quick_guide(PageSource(**entry["quest"]), PageSource(**entry["guide"]))
        for entry in entries
    ]


def golden_quest_order(directory: Path = GOLDEN_DIR) -> QuestOrder:
    """The whole order as of its ``revid``, already parsed: the page itself is far larger."""
    return QuestOrder.model_validate_json((directory / "quest_order.json").read_text("utf-8"))


def import_snapshot(
    knowledge: Database, path: Path, *, origin: str, clock: Clock = utcnow
) -> dict[str, int]:
    """Merge a snapshot page by page. Fully synced buckets are left alone.

    A snapshot is a sample, so it must never replace a complete catalogue with a few rows.
    """
    snapshot = load_snapshot(path)
    if extra := sorted(set(snapshot) - set(BUCKET_TABLES)):
        raise ValueError(f"{path.name}: {', '.join(extra)} can only be read from the wiki")
    counts: dict[str, int] = {}
    with knowledge.write() as conn:
        for bucket, rows in snapshot.items():
            state: dict[str, Any] = get_state(conn, f"bucket:{bucket}") or {}
            if state.get("coverage") == "full":
                counts[bucket] = 0
                continue
            column = BUCKETS[bucket].item_column
            scope = {row[column] for row in rows}
            counts[bucket] = replace_bucket_scope(conn, bucket, column, scope, rows)
            set_state(
                conn,
                f"bucket:{bucket}",
                {"coverage": "partial", "origin": origin, "synced_at": iso(clock())},
            )
    return counts


def seed_golden(
    knowledge: Database, *, directory: Path = GOLDEN_DIR, clock: Clock = utcnow
) -> dict[str, int]:
    counts = import_snapshot(
        knowledge, directory / "buckets.json", origin="golden fixtures", clock=clock
    )
    aliases = json.loads((directory / "aliases.json").read_text("utf-8"))
    guides = golden_guides(directory)
    order = golden_quest_order(directory)
    with knowledge.write() as conn:
        for alias, page in aliases.items():
            add_alias(conn, alias, page, "fixture")
        for guide in guides:
            cached = load_guide(conn, guide.quest_page)
            # Don't roll a guide fetched live back to the bundled revision.
            if cached is None or (cached[0].source_revid or 0) <= (guide.source_revid or 0):
                save_guide(conn, guide, origin="fixture", fetched_at=clock())
        held = quest_order_state(conn)
        if held is None or held.origin != "wiki":
            save_quest_order(conn, order, origin="fixture", fetched_at=clock())
    return {
        **counts,
        "guides": len(guides),
        "aliases": len(aliases),
        "quest_order": len(order.entries),
    }
