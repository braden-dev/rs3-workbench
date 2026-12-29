"""The wiki's structured data: ``action=bucket`` queries and local JSON snapshots."""

import json
import unicodedata
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rs3_workbench.adapters.wiki_http import PoliteClient
from rs3_workbench.errors import UpstreamError

PAGE_SIZE = 500
# The most rows one Bucket query may return.
MAX_PAGE_SIZE = 5000
# Keeps generated queries comfortably below URL length limits.
MAX_OR_TERMS = 20

Row = dict[str, Any]


@dataclass(frozen=True)
class BucketSpec:
    name: str
    fields: tuple[str, ...]
    # Which column holds the item a row is about, for on-demand per-item fetches.
    item_column: str = "page_name"
    # Columns that no two rows may agree on. Two that do contradict each other.
    unique: tuple[str, ...] = ()
    # The wiki really does list some shop lines, drops and monsters twice, word for word. Those
    # count once. Anywhere else a repeated row means that the answer can't be trusted.
    has_repeated_lines: bool = False


BUCKETS: dict[str, BucketSpec] = {
    spec.name: spec
    for spec in (
        BucketSpec(
            "infobox_item",
            (
                # "Page#variant". Tells apart variants whose other columns are all the same.
                "page_name_sub",
                "item_name",
                "item_id",
                "is_members_only",
                "tradeable",
                "stackable",
                "bankable",
                "disassembleable",
                "examine",
                "value",
                "version_anchor",
            ),
            unique=("page_name", "page_name_sub", "item_name", "version_anchor"),
        ),
        BucketSpec(
            "recipe",
            (
                "page_name_sub",
                "sequence",
                "production_output",
                "production_main_output",
                "uses_material",
                "uses_tool",
                "uses_skill",
                "uses_facility",
                "is_boostable",
                "is_members_only",
                "production_json",
            ),
        ),
        BucketSpec(
            "storeline",
            (
                "sold_item",
                "store_sell_price",
                "store_buy_price",
                "store_currency",
                "store_stock",
                "stock_limitation",
                "store_location",
                "is_historical",
                "is_members_only",
                "store_notes",
            ),
            item_column="sold_item",
            has_repeated_lines=True,
        ),
        BucketSpec(
            "disassembly",
            (
                "name",
                "category",
                "level",
                "normal_materials",
                "special_materials",
                "required_quantity",
                "json",
            ),
        ),
        BucketSpec(
            "infobox_monster",
            (
                "name",
                "version_anchor",
                "combat_level",
                "life_points",
                "slayer_level",
                "weakness",
                "attack_style",
                "is_members_only",
            ),
            has_repeated_lines=True,
        ),
        BucketSpec(
            "dropsline",
            ("item_name", "drop_json", "rare_drop_table"),
            item_column="item_name",
            has_repeated_lines=True,
        ),
        BucketSpec(
            "infobox_quest",
            (
                "name",
                "id",
                "official_difficulty",
                "official_series",
                "start_area",
                "quest_type",
                "subquest_of",
                "is_members_only",
                "official_age",
                "official_timeline",
                "official_nth_in_series",
                "release_date",
                "removal_date",
            ),
        ),
        BucketSpec(
            "infobox_artefact", ("name", "culture", "dig_site", "excavation_hotspot", "chronotes")
        ),
        # The rest are only read for the catalogues of ``adapters/wiki_catalogues.py``. Some shops
        # and places have several infoboxes on their page, and some of those are alike.
        BucketSpec(
            "infobox_seed",
            ("level", "seed", "patch", "yield_per_harvest", "crop_json"),
            has_repeated_lines=True,
        ),
        BucketSpec(
            "infobox_shop",
            ("location", "owner", "is_members_only", "league_region", "json"),
            has_repeated_lines=True,
        ),
        BucketSpec(
            "infobox_location",
            ("location", "league_region", "teleport", "is_members_only"),
            has_repeated_lines=True,
        ),
        BucketSpec(
            "resource_locations",
            (
                "location",
                "league_region",
                "resource_location_type",
                "skill",
                "requirements",
                "resource",
                "count",
            ),
            has_repeated_lines=True,
        ),
        BucketSpec(
            "infobox_mine_location",
            ("site", "instances", "map_args", "version"),
            has_repeated_lines=True,
        ),
        BucketSpec("fishingspotlocline", ("location", "json"), has_repeated_lines=True),
        BucketSpec("infobox_ore", ("name", "level", "ore"), has_repeated_lines=True),
        BucketSpec(
            "infobox_excavation_hotspot",
            ("level", "dig_site", "materials", "artefacts"),
            has_repeated_lines=True,
        ),
        BucketSpec(
            "quest_rewards",
            ("quest_points", "rewards", "rewards_skill", "rewards_skill_xp"),
            has_repeated_lines=True,
        ),
    )
}


def lua_string(value: str) -> str:
    """Quote for the Bucket query language, which is evaluated as Lua."""
    escaped = value.replace("\\", "\\\\").replace("'", "\\'").replace("\n", " ")
    return f"'{escaped}'"


class BucketClient:
    def __init__(self, client: PoliteClient, *, page_size: int = PAGE_SIZE) -> None:
        self._client = client
        self._page_size = page_size

    async def fetch_all(self, bucket: str) -> list[Row]:
        """Every row. Raises rather than returning a partial set if any page fails."""
        spec = BUCKETS[bucket]
        return _without_repeats(spec, await self._paginate(spec, where=None))

    async def fetch_where(self, bucket: str, column: str, values: Iterable[str]) -> list[Row]:
        """Rows whose ``column`` equals any of ``values``, ignoring case as the wiki does."""
        spec = BUCKETS[bucket]
        # One spelling each, or the same rows would come back from two different requests.
        unique = sorted({_collation_key(value): value for value in values}.values())
        rows: list[Row] = []
        for chunk in chunked(unique, MAX_OR_TERMS):
            terms = ",".join(f"{{{lua_string(column)},{lua_string(value)}}}" for value in chunk)
            rows += await self._paginate(spec, where=f"bucket.Or({terms})")
        return _without_repeats(spec, rows)

    async def _paginate(self, spec: BucketSpec, where: str | None) -> list[Row]:
        """Read every row in page-name order, continuing from a *name* instead of an offset.

        Bucket has no unique row key. Rows of one wiki page tie in the sort, and tied rows may
        come back in any order, so counting offsets can repeat one and skip another. Each
        request here starts again at the first page name that might have been cut off, which
        always yields that page's rows together. It also makes progress checkable: a response
        that doesn't start there, brings back an earlier page, or lacks a row that was already
        seen for the page that was cut off, is refused.
        """
        rows: list[Row] = []
        accepted: set[str] = set()
        # Rows seen so far of the page that was cut off, in whatever order they came.
        cut_off: Counter[str] = Counter()
        cursor: str | None = None
        limit = self._page_size
        while True:
            page = await self._fetch_page(spec, where, cursor, limit)
            if cursor is not None:
                starts_at = _collation_key(page[0]["page_name"]) if page else None
                repeats = accepted.intersection(row["page_name"] for row in page)
                if starts_at != _collation_key(cursor) or repeats:
                    raise UpstreamError(
                        f"Bucket '{spec.name}' repeated or skipped rows between pages"
                    )
            if len(page) < limit:
                _check_none_lost(spec, cut_off, page)
                return rows + page
            last = _collation_key(page[-1]["page_name"])
            complete = len(page)
            while complete and _collation_key(page[complete - 1]["page_name"]) == last:
                complete -= 1
            trailing = Counter(map(_canonical, page[complete:]))
            if complete:
                _check_none_lost(spec, cut_off, page[:complete])
                cut_off = trailing
                rows += page[:complete]
                accepted.update(row["page_name"] for row in page[:complete])
                cursor = page[complete]["page_name"]
                limit = self._page_size
            elif limit < MAX_PAGE_SIZE:
                cut_off |= trailing
                limit = min(limit * 4, MAX_PAGE_SIZE)  # one wiki page filled all of it
            else:
                raise UpstreamError(f"Bucket '{spec.name}' has too many rows for one wiki page")

    async def _fetch_page(
        self, spec: BucketSpec, where: str | None, cursor: str | None, limit: int
    ) -> list[Row]:
        columns = ",".join(lua_string(field) for field in ("page_name", *spec.fields))
        conditions = f".where({where})" if where else ""
        if cursor is not None:
            conditions += f".where({{'page_name','>=',{lua_string(cursor)}}})"
        payload = await self._client.wiki(
            {
                "action": "bucket",
                "query": f"bucket({lua_string(spec.name)}).select({columns}){conditions}"
                f".orderBy('page_name','asc').limit({limit}).run()",
            }
        )
        page = payload.get("bucket")
        if not isinstance(page, list) or not all(_is_row(row) for row in page):
            raise UpstreamError(f"Bucket '{spec.name}' answered with something other than rows")
        if len(page) > limit:
            raise UpstreamError(f"Bucket '{spec.name}' ignored the page size")
        return page


def _check_none_lost(spec: BucketSpec, seen: Counter[str], group: Iterable[Row]) -> None:
    if seen - Counter(map(_canonical, group)):
        raise UpstreamError(f"Bucket '{spec.name}' lost rows between pages")


def _without_repeats(spec: BucketSpec, rows: list[Row]) -> list[Row]:
    distinct = {_canonical(row): row for row in rows}
    if len(distinct) < len(rows) and not spec.has_repeated_lines:
        raise UpstreamError(f"Bucket '{spec.name}' answered with the same row twice")
    if spec.unique:
        names = Counter(tuple(row.get(column) for column in spec.unique) for row in rows)
        if clash := next((name for name, count in names.items() if count > 1), None):
            raise UpstreamError(f"Bucket '{spec.name}' has two versions of '{clash[0]}'")
    return list(distinct.values())


def _canonical(row: Row) -> str:
    return json.dumps(row, sort_keys=True)


def _collation_key(name: str) -> str:
    """Equal for names that the wiki's database may sort as ties: case and accents."""
    text = unicodedata.normalize("NFKD", name)
    return "".join(c for c in text if not unicodedata.combining(c)).casefold()


def load_snapshot(path: Path) -> dict[str, list[Row]]:
    """Read ``{bucket_name: [row, ...]}`` captured from the Bucket API, for offline use."""
    data = json.loads(path.read_text("utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path.name}: expected an object keyed by bucket name")
    unknown = sorted(set(data) - set(BUCKETS))
    if unknown:
        raise ValueError(f"{path.name}: unknown buckets {', '.join(unknown)}")
    for name, rows in data.items():
        if not isinstance(rows, list) or not all(_is_row(row) for row in rows):
            raise ValueError(f"{path.name}: '{name}' must be a list of rows with a page_name")
    return data


def _is_row(row: Any) -> bool:
    return (
        isinstance(row, dict) and bool(row.get("page_name")) and isinstance(row["page_name"], str)
    )


def chunked[T](values: Sequence[T], size: int) -> Iterable[Sequence[T]]:
    for start in range(0, len(values), size):
        yield values[start : start + size]
