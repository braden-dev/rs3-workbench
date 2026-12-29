"""Writes to, and generic reads from, ``knowledge.db``.

Bucket rows are replaced per *scope* (a whole bucket, or every row for certain pages) inside
the caller's transaction, so readers see either the old complete set or the new one.
"""

import json
import re
import sqlite3
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from typing import Any

from rs3_workbench.clock import iso, parse_iso, utcnow

Row = dict[str, Any]


def normalise_name(name: str) -> str:
    """Comparison key: case, accents, punctuation and apostrophe style are ignored."""
    text = unicodedata.normalize("NFKD", name)
    text = "".join(c for c in text if not unicodedata.combining(c)).casefold()
    return " ".join(re.findall(r"\w+", re.sub(r"['’`]", "", text)))


_QUEST_SUFFIX = re.compile(r"\s*\((?:mini)?quest\)\s*$", re.IGNORECASE)


def quest_key(title: str) -> str:
    """Comparison key for quests. The wiki has "Father and Son (miniquest)" and "Raksha, the
    Shadow Colossus (quest)" where Jagex leaves out what is in brackets."""
    return normalise_name(_QUEST_SUFFIX.sub("", title))


# Pages with nothing on them but quests that were taken out of the game.
REMOVED_QUEST_PAGES = (
    "SELECT page_name FROM quests GROUP BY page_name COLLATE NOCASE"
    " HAVING count(*) = count(removal_date)"
)


def is_removed_quest(conn: sqlite3.Connection, page: str) -> bool:
    query = f"SELECT 1 FROM ({REMOVED_QUEST_PAGES}) WHERE page_name = ? COLLATE NOCASE"
    return conn.execute(query, (page,)).fetchone() is not None


def removed_quest_called(conn: sqlite3.Connection, name: str) -> str | None:
    """The page of the removed quest with this name. One that is still in the game may have taken
    the name over: look for that first."""
    wanted = quest_key(name)
    for row in conn.execute("SELECT page_name, name FROM quests WHERE removal_date IS NOT NULL"):
        if wanted in (quest_key(row["page_name"]), quest_key(row["name"])):
            return row["page_name"]
    return None


@dataclass(frozen=True)
class QuestIds:
    """Jagex's ids, as far as the catalogue here knows them. None is in both."""

    current: frozenset[int] = frozenset()
    removed: frozenset[int] = frozenset()


def quest_ids(conn: sqlite3.Connection) -> QuestIds:
    rows = conn.execute(
        "SELECT quest_id, min(removal_date IS NOT NULL) AS is_removed FROM quests"
        " WHERE quest_id IS NOT NULL GROUP BY quest_id"
    ).fetchall()
    return QuestIds(
        current=frozenset(row["quest_id"] for row in rows if not row["is_removed"]),
        removed=frozenset(row["quest_id"] for row in rows if row["is_removed"]),
    )


def _flag(value: Any) -> int | None:
    """Bucket booleans: real ones (formatversion 2), ``""`` for true (v1), or text."""
    match value:
        case bool():
            return int(value)
        case "" | "true" | "True" | "Yes" | "yes":
            return 1
        case "false" | "False" | "No" | "no":
            return 0
        case _:
            return None


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _hash(row: Row) -> str:
    return sha256(json.dumps(row, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _json_object(text: str | None) -> dict[str, Any]:
    try:
        value = json.loads(text or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


@dataclass(frozen=True)
class BucketTable:
    table: str
    to_columns: Callable[[Row], Row]
    entity_kind: str | None = None
    entity_name: str = "name"
    entity_body: Callable[[Row], str] = lambda _columns: ""


def _variant(row: Row) -> str | None:
    # The wiki's placeholder for pages without variants.
    anchor = row.get("version_anchor")
    return None if anchor == "DEFAULT" else anchor


def _item(row: Row) -> Row:
    return {
        "variant": _variant(row),
        "item_name": row.get("item_name") or row["page_name"],
        "item_ids_json": _dumps(row.get("item_id") or []),
        "is_members_only": _flag(row.get("is_members_only")),
        "tradeable": _flag(row.get("tradeable")),
        "stackable": _flag(row.get("stackable")),
        "bankable": _flag(row.get("bankable")),
        "disassembleable": _flag(row.get("disassembleable")),
        "examine": row.get("examine"),
        "value": row.get("value"),
    }


def _recipe(row: Row) -> Row:
    return {
        "sequence": row.get("sequence"),
        "production_output_json": _dumps(row.get("production_output") or []),
        "production_main_output_json": _dumps(row.get("production_main_output") or []),
        "uses_material_json": _dumps(row.get("uses_material") or []),
        "uses_tool_json": _dumps(row.get("uses_tool") or []),
        "uses_skill_json": _dumps(row.get("uses_skill") or []),
        "uses_facility_json": _dumps(row.get("uses_facility") or []),
        "is_boostable_json": _dumps(row.get("is_boostable") or []),
        "is_members_only": _flag(row.get("is_members_only")),
        "production_json": row.get("production_json") or "{}",
    }


def _store_line(row: Row) -> Row:
    return {
        "sold_item": row.get("sold_item") or "",
        "store_sell_price": row.get("store_sell_price"),
        "store_buy_price": row.get("store_buy_price"),
        "store_currency_json": _dumps(row.get("store_currency") or []),
        "store_stock": row.get("store_stock"),
        "stock_limitation": row.get("stock_limitation"),
        "store_location": row.get("store_location"),
        "is_historical": _flag(row.get("is_historical")),
        "is_members_only": _flag(row.get("is_members_only")),
        "store_notes": row.get("store_notes"),
    }


def _disassembly(row: Row) -> Row:
    return {
        "name": row.get("name") or row["page_name"],
        "category": row.get("category"),
        "level": row.get("level"),
        "normal_materials_json": _dumps(row.get("normal_materials") or []),
        "special_materials_json": _dumps(row.get("special_materials") or []),
        "required_quantity": row.get("required_quantity"),
        "payload_json": row.get("json") or "{}",
    }


def _monster(row: Row) -> Row:
    return {
        "variant": _variant(row),
        "name": row.get("name") or row["page_name"],
        "combat_level": row.get("combat_level"),
        "life_points": row.get("life_points"),
        "slayer_level": row.get("slayer_level"),
        "weakness_json": _dumps(row.get("weakness") or []),
        "attack_style_json": _dumps(row.get("attack_style") or []),
        "is_members_only": _flag(row.get("is_members_only")),
    }


def _drop(row: Row) -> Row:
    return {
        "item_name": row.get("item_name") or "",
        "drop_json": row.get("drop_json") or "{}",
        "rare_drop_table": _flag(row.get("rare_drop_table")),
    }


def _quest(row: Row) -> Row:
    return {
        "name": row.get("name") or row["page_name"],
        "quest_id": row.get("id"),
        "official_difficulty": row.get("official_difficulty"),
        "official_series": row.get("official_series"),
        "start_area": row.get("start_area"),
        "quest_type": row.get("quest_type"),
        "subquest_of": row.get("subquest_of"),
        "is_members_only": _flag(row.get("is_members_only")),
        "official_age": row.get("official_age"),
        "official_timeline": row.get("official_timeline"),
        "official_nth_in_series": row.get("official_nth_in_series"),
        "release_date": row.get("release_date"),
        "removal_date": row.get("removal_date"),
    }


def _artefact(row: Row) -> Row:
    return {
        "name": row.get("name") or row["page_name"],
        "culture": row.get("culture"),
        "dig_site": row.get("dig_site"),
        "excavation_hotspot": row.get("excavation_hotspot"),
        "chronotes": row.get("chronotes"),
    }


BUCKET_TABLES: dict[str, BucketTable] = {
    "infobox_item": BucketTable("items", _item, "item", "item_name", lambda c: c["examine"] or ""),
    "recipe": BucketTable("recipes", _recipe),
    "storeline": BucketTable("store_lines", _store_line),
    "disassembly": BucketTable("disassembly", _disassembly),
    "infobox_monster": BucketTable("monsters", _monster, "monster"),
    "dropsline": BucketTable("drops", _drop),
    "infobox_quest": BucketTable(
        "quests",
        _quest,
        "quest",
        "name",
        lambda c: " ".join(filter(None, (c["official_series"], c["start_area"]))),
    ),
    "infobox_artefact": BucketTable(
        "artefacts",
        _artefact,
        "artefact",
        "name",
        lambda c: " ".join(filter(None, (c["culture"], c["dig_site"]))),
    ),
}


# ---------------------------------------------------------------------- bucket publishing


def replace_bucket(conn: sqlite3.Connection, bucket: str, rows: Iterable[Row]) -> int:
    """Publish a complete bucket, discarding whatever was there."""
    conn.execute(f"DELETE FROM {BUCKET_TABLES[bucket].table}")
    conn.execute("DELETE FROM entities WHERE source = ?", (bucket,))
    return _insert_rows(conn, bucket, rows)


def replace_bucket_scope(
    conn: sqlite3.Connection, bucket: str, column: str, values: Iterable[str], rows: Iterable[Row]
) -> int:
    """Replace only the rows whose ``column`` (``page_name`` or the item column) is in scope.

    So is every key that ``rows`` themselves have. The wiki ignores case and accents when asked
    for "NOVA", so its answer may bring all of "Nova" too, which must not end up here twice.
    """
    spec = BUCKET_TABLES[bucket]
    if column not in {"page_name", "sold_item", "item_name"}:
        raise ValueError(f"Unsupported scope column: {column}")
    rows = list(rows)
    for value in {*values, *(row[column] for row in rows if row.get(column))}:
        conn.execute(f"DELETE FROM {spec.table} WHERE {column} = ?", (value,))
        if column == "page_name":
            conn.execute("DELETE FROM entities WHERE source = ? AND page_name = ?", (bucket, value))
    return _insert_rows(conn, bucket, rows)


def _insert_rows(conn: sqlite3.Connection, bucket: str, rows: Iterable[Row]) -> int:
    spec = BUCKET_TABLES[bucket]
    count = 0
    shops: set[str] = set()
    materials: set[str] = set()
    for row in rows:
        columns = {
            "page_name": row["page_name"], **spec.to_columns(row), "source_hash": _hash(row)
        }  # fmt: skip
        cursor = conn.execute(
            f"INSERT INTO {spec.table} ({', '.join(columns)}) "
            f"VALUES ({', '.join('?' * len(columns))})",
            tuple(columns.values()),
        )
        count += 1
        # A removed quest would be found instead of the one that took over its name.
        if spec.entity_kind and not columns.get("removal_date"):
            add_entity(
                conn,
                kind=spec.entity_kind,
                page_name=row["page_name"],
                variant=columns.get("variant"),
                name=columns[spec.entity_name],
                body=spec.entity_body(columns),
                source=bucket,
            )
        if bucket == "recipe":
            _index_recipe_outputs(conn, cursor.lastrowid, row)
        elif bucket == "storeline":
            shops.add(row["page_name"])
        elif bucket == "disassembly":
            materials |= _index_materials(conn, cursor.lastrowid, row)
    for shop in sorted(shops):
        _add_entity_once(conn, "shop", shop, bucket)
    # Invention materials have no item infobox, so they are only discoverable from here.
    for material in sorted(materials):
        _add_entity_once(conn, "material", material, bucket)
    return count


def _index_recipe_outputs(conn: sqlite3.Connection, recipe_id: int | None, row: Row) -> None:
    names = {*(row.get("production_main_output") or []), *(row.get("production_output") or [])}
    for output in _json_object(row.get("production_json")).get("outputs") or []:
        names |= {output.get("name"), output.get("page")}
    conn.executemany(
        "INSERT OR IGNORE INTO recipe_outputs (recipe_id, output_name) VALUES (?, ?)",
        [(recipe_id, name) for name in names if name],
    )


def _index_materials(conn: sqlite3.Connection, disassembly_id: int | None, row: Row) -> set[str]:
    payload = _json_object(row.get("json"))
    weights = payload.get("materials")
    weights = weights if isinstance(weights, dict) else {}
    total = payload.get("totalweight") or sum(weights.values()) or None
    special = set(row.get("special_materials") or [])
    names = special | set(row.get("normal_materials") or [])
    conn.executemany(
        "INSERT OR IGNORE INTO disassembly_materials (disassembly_id, material, is_special, share)"
        " VALUES (?, ?, ?, ?)",
        [
            (
                disassembly_id,
                name,
                int(name in special),
                weights[name] / total if total and name in weights else None,
            )
            for name in sorted(names)
        ],
    )
    return names


# ------------------------------------------------------------------------ entities / aliases


def add_entity(
    conn: sqlite3.Connection,
    *,
    kind: str,
    page_name: str,
    name: str,
    source: str,
    variant: str | None = None,
    body: str = "",
) -> None:
    conn.execute(
        "INSERT INTO entities (kind, page_name, variant, name, norm_name, body, source)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (kind, page_name, variant, name, normalise_name(name), body, source),
    )


def _add_entity_once(conn: sqlite3.Connection, kind: str, name: str, source: str) -> None:
    exists = conn.execute(
        "SELECT 1 FROM entities WHERE source = ? AND page_name = ? AND kind = ?",
        (source, name, kind),
    ).fetchone()
    if not exists:
        add_entity(conn, kind=kind, page_name=name, name=name, source=source)


def add_alias(conn: sqlite3.Connection, alias: str, page_name: str, source: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO entity_aliases (norm_alias, alias, page_name, source)"
        " VALUES (?, ?, ?, ?)",
        (normalise_name(alias), alias, page_name, source),
    )


# ------------------------------------------------------------------- sync state / live cache


def get_state(conn: sqlite3.Connection, key: str) -> Any:
    row = conn.execute("SELECT value_json FROM sync_state WHERE key = ?", (key,)).fetchone()
    return json.loads(row["value_json"]) if row else None


def set_state(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute(
        "INSERT INTO sync_state (key, value_json, updated_at) VALUES (?, ?, ?)"
        " ON CONFLICT (key) DO UPDATE SET value_json = excluded.value_json,"
        " updated_at = excluded.updated_at",
        (key, _dumps(value), iso(utcnow())),
    )


@dataclass(frozen=True)
class CacheEntry:
    payload: Any
    fetched_at: datetime
    ttl_seconds: int

    def is_fresh(self, now: datetime) -> bool:
        return (now - self.fetched_at).total_seconds() < self.ttl_seconds


def cache_get(conn: sqlite3.Connection, namespace: str, key: str) -> CacheEntry | None:
    row = conn.execute(
        "SELECT * FROM live_cache WHERE namespace = ? AND cache_key = ?", (namespace, key)
    ).fetchone()
    if row is None:
        return None
    return CacheEntry(
        json.loads(row["payload_json"]), parse_iso(row["fetched_at"]), row["ttl_seconds"]
    )


def cache_put(
    conn: sqlite3.Connection,
    namespace: str,
    entries: Iterable[tuple[str, Any]],
    *,
    fetched_at: datetime,
    ttl_seconds: int,
) -> None:
    stamp = iso(fetched_at)
    conn.executemany(
        "INSERT OR REPLACE INTO live_cache"
        " (namespace, cache_key, payload_json, fetched_at, ttl_seconds) VALUES (?, ?, ?, ?, ?)",
        ((namespace, key, _dumps(payload), stamp, ttl_seconds) for key, payload in entries),
    )
