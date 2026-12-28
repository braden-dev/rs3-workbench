"""Hands out the desktop app's releases, which installed copies update themselves from.

Open to everyone who can reach the server: the updater has no way to sign in. What is here is
meant for the public anyway, and the app installs only what carries the right signature. So all
that matters is that nothing else can be fetched this way, whatever ends up in the folder.
"""

import os
import re
from pathlib import Path

from fastapi import APIRouter
from starlette.responses import FileResponse, Response

from rs3_workbench.api.errors import error_response
from rs3_workbench.api.routes import ServicesDep

# Not under "/api", and not for the web client's types either.
router = APIRouter(include_in_schema=False)

MANIFEST = "latest.json"
# The only other address there is: "v1.2.3/Some-package.rpm". Written out instead of cleaned up,
# so there's no place in it for "..", a hidden file, a backslash or anything encoded.
_PACKAGE = re.compile(
    r"v[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?"
    r"/[A-Za-z0-9][A-Za-z0-9._-]*\.(?:AppImage|rpm|exe|msi|sig)"
)
_NOSNIFF = {"X-Content-Type-Options": "nosniff"}


@router.api_route("/releases", methods=["GET", "HEAD"])
@router.api_route("/releases/{path:path}", methods=["GET", "HEAD"])
def release(services: ServicesDep, path: str = "") -> Response:
    """``latest.json``, or a package by the tag it was released under."""
    file = find_release_file(services.settings.releases_dir, path)
    if file is None:
        response = error_response(404, "not_found", "There is no such release")
        # A cache in between would go on saying so after it is published.
        response.headers.update({**_NOSNIFF, "Cache-Control": "no-store"})
        return response
    if path == MANIFEST:
        headers = {**_NOSNIFF, "Cache-Control": "no-store, must-revalidate"}
        return FileResponse(file, media_type="application/json", headers=headers)
    return FileResponse(
        file,
        media_type="application/octet-stream",
        filename=file.name,
        headers={**_NOSNIFF, "Cache-Control": "public, max-age=31536000, immutable"},
    )


def find_release_file(releases_dir: Path | None, path: str) -> Path | None:
    """The file at this address, if it is one to hand out."""
    if releases_dir is None or not (path == MANIFEST or _PACKAGE.fullmatch(path)):
        return None
    try:
        root = releases_dir.resolve(strict=True)
        file = (root / path).resolve(strict=True)
        # Anywhere else means a link, which could lead out of the folder, or to a file in it that
        # has no address of its own.
        if file != root / path or not file.is_file() or not os.access(file, os.R_OK):
            return None
    except (OSError, RuntimeError):  # the latter for links that go round in circles
        return None
    return file
