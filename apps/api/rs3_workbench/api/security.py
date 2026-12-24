"""Guards against other web pages, for an app that is reachable from a browser.

Any web page the player visits can send requests to ``localhost`` or the LAN. The Host check
stops DNS rebinding; the Origin check stops other sites from changing anything.
"""

from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send

from rs3_workbench.api.errors import error_response
from rs3_workbench.config import Settings, is_loopback_host

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_FORWARDED_HEADERS = (
    "forwarded",
    "via",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-proto",
    "x-real-ip",
)


class SameOriginWrites:
    """Refuses state-changing requests sent by a page from another origin."""

    def __init__(self, app: ASGIApp, allowed_origins: list[str]) -> None:
        self._app = app
        self._allowed = {origin.rstrip("/") for origin in allowed_origins}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] not in _SAFE_METHODS:
            request = Request(scope)
            origin = request.headers.get("origin")
            # No Origin means it wasn't a browser page: curl, scripts, tests.
            if origin is not None and not self._is_allowed(origin, request):
                response = error_response(403, "forbidden", "Requests from this site are refused")
                await response(scope, receive, send)
                return
        await self._app(scope, receive, send)

    def _is_allowed(self, origin: str, request: Request) -> bool:
        # Hosts are compared without the scheme, which a TLS-terminating proxy changes.
        return origin in self._allowed or urlsplit(origin).netloc == request.headers.get("host")


def is_forwarded(request: Request) -> bool:
    return any(header in request.headers for header in _FORWARDED_HEADERS)


def is_direct_loopback(request: Request) -> bool:
    """True only for a connection from this machine that no proxy passed along."""
    if request.client is None or is_forwarded(request):
        return False
    return is_loopback_host(request.client.host)


def install_security(app: FastAPI, settings: Settings) -> None:
    # Added innermost first: Host is checked before anything else runs.
    app.add_middleware(SameOriginWrites, allowed_origins=settings.cors_origins)
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_methods=["*"],
            allow_headers=["authorization", "content-type"],
        )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.effective_allowed_hosts)
