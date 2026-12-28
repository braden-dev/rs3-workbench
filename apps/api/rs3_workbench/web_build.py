"""Which build of the web client this server hands out."""

import re
from hashlib import sha256
from pathlib import Path

NO_BUILD = "dev"
# Written into it by ``apps/web/vite.config.ts``, which gives the same to the client's own code.
_MARK = re.compile(rb'<meta name="web-build" content="([0-9a-f]{12})"')


def web_build(dist_dir: Path) -> str:
    """Twelve hex digits that change with the client, or "dev" if none has been built.

    The desktop app has a client of its own and compares. A file can't contain its own hash, so
    a build is marked with that of its sources; one without a mark is known by its own.
    """
    try:
        page = (dist_dir / "index.html").read_bytes()
    except OSError:
        return NO_BUILD
    mark = _MARK.search(page)
    return mark[1].decode() if mark else sha256(page).hexdigest()[:12]
