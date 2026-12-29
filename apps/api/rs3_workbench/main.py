"""The application: API plus, when it has been built, the web client."""

import json
import logging
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn
from fastapi import APIRouter, Depends, FastAPI
from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

from rs3_workbench import __version__, sidecar
from rs3_workbench.api.auth import Authenticator
from rs3_workbench.api.deps import get_principal
from rs3_workbench.api.errors import install_error_handlers
from rs3_workbench.api.routes import (
    accounts,
    ai,
    chat,
    feedback,
    notes,
    places,
    releases,
    runs,
    session,
    sync,
    wiki,
    world,
)
from rs3_workbench.api.security import install_security
from rs3_workbench.config import Settings
from rs3_workbench.services import Services, build_services

log = logging.getLogger(__name__)

ServiceFactory = Callable[[Settings], Services]


def create_app(
    settings: Settings | None = None, service_factory: ServiceFactory = build_services
) -> FastAPI:
    settings = settings or Settings()
    authenticator = Authenticator(settings)  # refuses unsafe settings before opening anything
    services = service_factory(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if services.auto_sync.is_enabled:
            services.start_background(services.auto_sync.run())
        if services.player_sync.is_enabled:
            services.start_background(services.player_sync.run())
        yield
        await services.aclose()  # which also stops what runs in the background

    app = FastAPI(title="RS3 Workbench", version=__version__, lifespan=lifespan)
    app.state.services = services
    app.state.authenticator = authenticator
    install_error_handlers(app)
    install_security(app, settings)

    app.include_router(world.public_router, prefix="/api")
    api = APIRouter(prefix="/api", dependencies=[Depends(get_principal)])
    for routes in (session, world, places, accounts, notes, runs, ai, chat, feedback, sync, wiki):
        api.include_router(routes.router)
    for module in services.modules:
        router = APIRouter(tags=[module.module_id])
        module.register_routes(router)
        api.include_router(router)
    app.include_router(api)
    app.include_router(releases.router)  # before the web client, which answers to all the rest

    if (settings.web_dist_dir / "index.html").is_file():
        app.mount("/", WebClient(settings.web_dist_dir))
    elif not settings.sidecar_mode:  # the desktop app brings its own
        log.warning("No web build at %s; serving the API only", settings.web_dist_dir)
    return app


class WebClient(StaticFiles):
    """The built single-page app. Unknown paths get ``index.html``, except where the server
    itself answers: under ``/api`` and ``/releases``."""

    def __init__(self, directory: Path) -> None:
        super().__init__(directory=directory, html=True)

    async def get_response(self, path: str, scope: Scope) -> Response:
        try:
            response = await super().get_response(path, scope)
        except HTTPException as exc:
            is_page = "." not in Path(path).name and not path.startswith(("api", "releases"))
            if exc.status_code != 404 or not is_page:
                raise
            path = "index.html"
            response = await super().get_response(path, scope)
        # Assets have hashed names; the documents that point at them must stay fresh.
        is_hashed = path.startswith("assets/")
        response.headers["Cache-Control"] = (
            "public, max-age=31536000, immutable" if is_hashed else "no-cache"
        )
        return response


def export_openapi() -> None:
    """Write the API contract that the web client's types are generated from."""
    with TemporaryDirectory() as scratch:
        app = create_app(Settings(data_dir=Path(scratch)))
        sys.stdout.write(json.dumps(app.openapi(), indent=2, sort_keys=True) + "\n")


def run() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    settings = Settings()
    if settings.sidecar_mode:
        sidecar.serve(settings, create_app)
        return
    # proxy_headers off: access checks need the real peer. One worker: see db/connection.py.
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, proxy_headers=False)


if __name__ == "__main__":
    run()
