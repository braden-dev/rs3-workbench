"""Quest dependencies. Keep the module's titles even without an infobox catalogue."""

import sqlite3

from rs3_workbench.adapters.quest_prerequisites import Prerequisite
from rs3_workbench.db.knowledge import quest_key


def save_prerequisites(conn: sqlite3.Connection, rows: list[Prerequisite]) -> None:
    conn.execute("DELETE FROM quest_prerequisites")
    conn.executemany(
        "INSERT INTO quest_prerequisites"
        " (quest_page, prereq_kind, prereq_target, raw_text, position) VALUES (?, ?, ?, ?, ?)",
        rows,
    )


class Prerequisites:
    """Index once per read, matching wiki pages, display names and RuneMetrics titles."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._by_page: dict[str, list[Prerequisite]] = {}
        self._pages: dict[str, str] = {}
        self.ids: dict[str, int] = {}
        self.names: dict[str, str] = {}
        if not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='quest_prerequisites'"
        ).fetchone():
            return
        rows = conn.execute(
            "SELECT quest_page, prereq_kind, prereq_target, raw_text, position"
            " FROM quest_prerequisites ORDER BY quest_page, position"
        ).fetchall()
        if not rows:
            return
        for page, name, quest_id in conn.execute(
            "SELECT page_name, name, quest_id FROM quests WHERE removal_date IS NULL ORDER BY id"
        ):
            self._pages.setdefault(quest_key(name), page)
            self.names.setdefault(page, name)
            if quest_id is not None:
                self.ids.setdefault(page, quest_id)
        for page in self.names:
            self._pages[quest_key(page)] = page
        for row in rows:
            entry = Prerequisite(*row)
            page = self.page(entry.page)
            target = self.page(entry.target) if entry.target else ""
            if not target or quest_key(target) != quest_key(page):
                self._by_page.setdefault(quest_key(page), []).append(entry._replace(target=target))

    def page(self, title: str) -> str:
        return self._pages.get(quest_key(title), title)

    def direct(self, title: str) -> list[Prerequisite]:
        """One hop only, even if two pages point at one another."""
        return self._by_page.get(quest_key(self.page(title)), [])

    def chain(self, title: str, *, skip: set[str] | frozenset[str] = frozenset()) -> list[str]:
        """Visit dependencies first, pruning branches at completed quest keys."""
        root = self.page(title)
        seen: set[str] = set()
        ordered = []
        # An explicit stack keeps even a malformed, very deep wiki graph bounded.
        stack = [(root, False)]
        while stack:
            page, leaving = stack.pop()
            if leaving:
                if page != root:
                    ordered.append(page)
                continue
            key = quest_key(page)
            if key in seen or (page != root and key in skip):
                continue
            seen.add(key)
            stack.append((page, True))
            for entry in reversed(self.direct(page)):
                if entry.kind in ("quest", "partial_quest") and entry.target:
                    stack.append((entry.target, False))
        return ordered
