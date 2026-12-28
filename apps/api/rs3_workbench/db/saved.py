"""What the caches of wiki pages, ``articles.py`` and ``places.py``, have in common."""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


class Page(Protocol):
    @property
    def page(self) -> str: ...
    @property
    def page_id(self) -> int | None: ...
    @property
    def revid(self) -> int | None: ...


@dataclass(frozen=True)
class Saved[P: Page]:
    page: P
    fetched_at: datetime
